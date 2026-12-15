package com.elabrador.mobilenavigation;

import com.elabrador.mobilenavigation.archive.NavigationArchive;

import android.content.Context;
import android.os.SystemClock;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.FloatBuffer;
import java.nio.IntBuffer;
import java.nio.LongBuffer;
import java.util.Collections;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

import com.intel.realsense.librealsense.Intrinsic;

import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtProvider;
import ai.onnxruntime.OrtSession;
import org.tensorflow.lite.Interpreter;
import org.tensorflow.lite.gpu.GpuDelegate;

final class SemanticSegmenter implements AutoCloseable {
    private static final String TAG = "SemanticPipeline";
    private static final long MAP_LIFE_NANOS = TimeUnit.MILLISECONDS.toNanos(FrameEvidence.MAX_AGE_MILLIS);
    private static final long POSE_LIFE_NANOS = TimeUnit.MILLISECONDS.toNanos(FrameEvidence.MAX_AGE_MILLIS);
    private static final float OCTOMAP_RESOLUTION_METERS=0.2f;
    static org.json.JSONObject recordingConfiguration(){
        return RuntimeRecordingConfiguration.json("source","SemanticSegmenter runtime constants",
                "model_kind",BuildConfig.SEMANTIC_MODEL_KIND,"input_width",BuildConfig.SEMANTIC_MODEL_WIDTH,
                "input_height",BuildConfig.SEMANTIC_MODEL_HEIGHT,"output_width",BuildConfig.SEMANTIC_OUTPUT_WIDTH,
                "output_height",BuildConfig.SEMANTIC_OUTPUT_HEIGHT,"semantic_frame_interval",BuildConfig.SEMANTIC_FRAME_INTERVAL,
                "octomap_resolution_m",OCTOMAP_RESOLUTION_METERS,"pose_max_age_ns",POSE_LIFE_NANOS,
                "map_max_age_ns",USE_SWINL?TimeUnit.MILLISECONDS.toNanos(SemanticObservationPolicy.SWIN_MAP_MAX_MILLIS):MAP_LIFE_NANOS,
                "swin_projection_policy","capture pose for insertion; latest measured pose for display",
                "map_processing_source","Bundled native library identity in build_identity; semantic/planning assets archived separately");
    }
    interface Listener {
        void onStatus(String status);

        void onResult(Result result);
        default void onInference(InferenceTiming timing) {}

        void onError(String message);
    }

    static final class Result {
        final boolean isNotWalkable;
        final String label;
        final float areaRatio;
        final long inferenceMillis;
        final String backend;
        final float leftCost;
        final float centerCost;
        final float rightCost;
        final float obstacleDistance;
        final int semanticPointCount;
        final int octomapLeafCount;
        final int costGridKnownCount;
        final float groundHeight;
        final int groundClearedCells;
        final int[] localCostGrid;
        final int[] displayCostGrid;
        final VinsMono.Pose mapPose;
        final FrameEvidence evidence;

        Result(boolean isNotWalkable, String label, float areaRatio, long inferenceMillis,
               String backend, float leftCost, float centerCost, float rightCost,
               float obstacleDistance, int semanticPointCount, int octomapLeafCount, int costGridKnownCount,
               float groundHeight, int groundClearedCells, int[] localCostGrid) {
            this(isNotWalkable, label, areaRatio, inferenceMillis, backend, leftCost,
                    centerCost, rightCost, obstacleDistance, semanticPointCount,
                    octomapLeafCount, costGridKnownCount, groundHeight, groundClearedCells,
                    localCostGrid, null);
        }

        Result(boolean isNotWalkable, String label, float areaRatio, long inferenceMillis,
               String backend, float leftCost, float centerCost, float rightCost,
               float obstacleDistance, int semanticPointCount, int octomapLeafCount, int costGridKnownCount,
               float groundHeight, int groundClearedCells, int[] localCostGrid, VinsMono.Pose mapPose) {
            this(isNotWalkable,label,areaRatio,inferenceMillis,backend,leftCost,centerCost,rightCost,
                    obstacleDistance,semanticPointCount,octomapLeafCount,costGridKnownCount,
                    groundHeight,groundClearedCells,localCostGrid,mapPose,null);
        }
        private Result(boolean isNotWalkable, String label, float areaRatio, long inferenceMillis,
               String backend, float leftCost, float centerCost, float rightCost,
               float obstacleDistance, int semanticPointCount, int octomapLeafCount, int costGridKnownCount,
               float groundHeight, int groundClearedCells, int[] localCostGrid, VinsMono.Pose mapPose,
               FrameEvidence evidence) {
            this(isNotWalkable,label,areaRatio,inferenceMillis,backend,leftCost,centerCost,rightCost,
                    obstacleDistance,semanticPointCount,octomapLeafCount,costGridKnownCount,groundHeight,
                    groundClearedCells,localCostGrid,mapPose,evidence,localCostGrid);
        }
        private Result(boolean isNotWalkable,String label,float areaRatio,long inferenceMillis,
                       String backend,float leftCost,float centerCost,float rightCost,float obstacleDistance,
                       int semanticPointCount,int octomapLeafCount,int costGridKnownCount,float groundHeight,
                       int groundClearedCells,int[] localCostGrid,VinsMono.Pose mapPose,FrameEvidence evidence,
                       int[] displayCostGrid) {
            this.displayCostGrid=displayCostGrid;
            this.evidence=evidence;
            this.isNotWalkable = isNotWalkable;
            this.label = label;
            this.areaRatio = areaRatio;
            this.inferenceMillis = inferenceMillis;
            this.backend = backend;
            this.leftCost = leftCost;
            this.centerCost = centerCost;
            this.rightCost = rightCost;
            this.obstacleDistance = obstacleDistance;
            this.semanticPointCount = semanticPointCount;
            this.octomapLeafCount = octomapLeafCount;
            this.costGridKnownCount = costGridKnownCount;
            this.groundHeight = groundHeight;
            this.groundClearedCells = groundClearedCells;
            this.localCostGrid = localCostGrid;
            this.mapPose = mapPose;
        }

        Result withMapPose(VinsMono.Pose pose) {
            return new Result(isNotWalkable, label, areaRatio, inferenceMillis, backend,
                    leftCost, centerCost, rightCost, obstacleDistance, semanticPointCount,
                    octomapLeafCount, costGridKnownCount, groundHeight, groundClearedCells,
                    localCostGrid, pose, evidence,displayCostGrid);
        }

        Result withEvidence(FrameEvidence frame) {
            return new Result(isNotWalkable,label,areaRatio,inferenceMillis,backend,leftCost,centerCost,
                    rightCost,obstacleDistance,semanticPointCount,octomapLeafCount,costGridKnownCount,
                    groundHeight,groundClearedCells,localCostGrid,mapPose,frame,displayCostGrid);
        }
        Result withDisplayCostGrid(int[] display) {
            return new Result(isNotWalkable,label,areaRatio,inferenceMillis,backend,leftCost,centerCost,
                    rightCost,obstacleDistance,semanticPointCount,octomapLeafCount,costGridKnownCount,
                    groundHeight,groundClearedCells,localCostGrid,mapPose,evidence,display);
        }

        static Result waiting() {
            return new Result(false, "等待 Mask2Former", 0f, 0L, "未加载",
                    Float.NaN, Float.NaN, Float.NaN, Float.NaN, 0, 0, 0,
                    Float.NaN, 0, null);
        }
    }

    private static final String MODEL_ASSET = BuildConfig.SEMANTIC_MODEL_ASSET;
    private static final long MODEL_BYTES = BuildConfig.SEMANTIC_MODEL_BYTES;
    private static final int MODEL_WIDTH = BuildConfig.SEMANTIC_MODEL_WIDTH;
    private static final int MODEL_HEIGHT = BuildConfig.SEMANTIC_MODEL_HEIGHT;
    private static final int OUTPUT_WIDTH = BuildConfig.SEMANTIC_OUTPUT_WIDTH;
    private static final int OUTPUT_HEIGHT = BuildConfig.SEMANTIC_OUTPUT_HEIGHT;
    private static final boolean USE_SWINL = "SWINL_NPU".equals(BuildConfig.SEMANTIC_MODEL_KIND);
    private static final boolean USE_NEURON = "PIDNET_NEURON".equals(
            BuildConfig.SEMANTIC_MODEL_KIND);
    private static final boolean USE_PIDNET = USE_NEURON || "PIDNET_LITERT".equals(
            BuildConfig.SEMANTIC_MODEL_KIND);
    private static final int PIDNET_CLASS_COUNT = 19;
    private static final int[] PIDNET_TO_MAPILLARY = {
            13, 15, 17, 6, 3, 45, 48, 50, 30, 29,
            27, 19, 20, 55, 61, 54, 58, 57, 52
    };
    // Keep half of the Dimensity 9300+ cores available for VINS, USB and UI work.
    private static final int INFERENCE_THREADS = Math.max(1,
            Math.min(4, Runtime.getRuntime().availableProcessors()));
    private static final String[] LABELS = {
            "鸟", "动物", "路缘", "围栏", "护栏", "隔离设施", "墙体", "自行车道",
            "人行横道", "无障碍坡道", "停车区", "步行区", "轨道", "道路", "辅路", "人行道",
            "桥梁", "建筑物", "隧道", "行人", "骑自行车者", "骑摩托车者", "其他骑行者",
            "斑马线标线", "普通道路标线", "山体", "沙地", "天空", "积雪", "自然地形",
            "植被/草地", "水面", "横幅", "长椅", "自行车架", "广告牌", "排水口", "监控摄像头",
            "消防栓", "设备箱", "邮箱", "井盖", "电话亭", "坑洼", "路灯", "杆体", "标志框",
            "电线杆", "交通灯", "交通标志背面", "交通标志正面", "垃圾桶", "自行车", "船",
            "公交车", "汽车", "房车", "摩托车", "轨道车辆", "其他车辆", "拖车", "卡车",
            "轮式慢行工具", "相机支架", "采集车辆"
    };

    private final Context context;
    private final Listener listener;
    private final ExecutorService executor = Executors.newSingleThreadExecutor(runnable ->
            new Thread(runnable, "semantic-inference"));
    // Speculative work has no backlog. Saturation completes the future
    // exceptionally and the map worker falls back to the normal fit.
    private final ExecutorService phoneGeometry = new java.util.concurrent.ThreadPoolExecutor(
            1, 1, 0L, TimeUnit.SECONDS, new java.util.concurrent.SynchronousQueue<>(),
            task -> new Thread(task, "phone-ground-fit"));
    private final ExecutorService mapExecutor = Executors.newSingleThreadExecutor(runnable ->
            new Thread(runnable, "semantic-map"));
    private final AtomicBoolean inferencePending = new AtomicBoolean(false);
    private final Object inputQueueLock = new Object();
    private Runnable queuedInference;
    private final AtomicBoolean mapPending = new AtomicBoolean(false);
    private final AtomicLong droppedMapFrames = new AtomicLong();
    private final AtomicLong vinsGeneration = new AtomicLong();
    private final VinsPoseHistory vinsPoseHistory = new VinsPoseHistory();
    private final FloatBuffer inputBuffer = (USE_PIDNET || USE_SWINL) ? null : ByteBuffer
            .allocateDirect(3 * MODEL_WIDTH * MODEL_HEIGHT * Float.BYTES)
            .order(ByteOrder.nativeOrder())
            .asFloatBuffer();
    private volatile SwinlNpuEngine swinlEngine;
    private volatile boolean wantsPhoneSwinl = true;
    private volatile boolean phoneSwinlLoaded;
    private final ByteBuffer liteRtInputBytes = USE_PIDNET ? ByteBuffer
            .allocateDirect(3 * MODEL_WIDTH * MODEL_HEIGHT * Float.BYTES)
            .order(ByteOrder.nativeOrder()) : null;
    private final ByteBuffer liteRtOutputBytes = USE_PIDNET ? ByteBuffer
            .allocateDirect(PIDNET_CLASS_COUNT * OUTPUT_WIDTH * OUTPUT_HEIGHT * Float.BYTES)
            .order(ByteOrder.nativeOrder()) : null;
    private final Object pidNetBufferLock = new Object();
    private int[] maskBuffer = new int[OUTPUT_WIDTH * OUTPUT_HEIGHT];
    private float[] confidenceBuffer = new float[OUTPUT_WIDTH * OUTPUT_HEIGHT];
    private int[] recycledMaskBuffer = USE_PIDNET
            ? new int[OUTPUT_WIDTH * OUTPUT_HEIGHT] : null;
    private float[] recycledConfidenceBuffer = USE_PIDNET
            ? new float[OUTPUT_WIDTH * OUTPUT_HEIGHT] : null;
    private volatile OrtSession session;
    private volatile Interpreter liteRtInterpreter;
    private volatile GpuDelegate liteRtGpuDelegate;
    private volatile long neuronHandle;
    private final long[] neuronTimings = new long[3];
    private long neuronFrameCount;
    private long inferenceLogCount;
    private long mapRateStarted;
    private long mapRateCount;
    private long mapStageLogCount;
    private volatile String backend = "CPU";
    private volatile boolean closed;
    private volatile long octomapHandle;
    private volatile VinsMono.Pose vinsPose;
    private static final class OctomapSnapshot {
        final float[] leaves;
        final LocalMapStabilizer.Snapshot stable;
        final Result result;
        OctomapSnapshot(float[] leaves, LocalMapStabilizer.Snapshot stable, Result result) {
            this.result=result;
            this.leaves = leaves;
            this.stable = stable;
        }
    }
    private final LocalMapStabilizer localMapStabilizer = new LocalMapStabilizer();
    private volatile OctomapSnapshot latestOctomap;
    private volatile Result latestResult;
    private volatile InferenceTiming latestInference;
    InferenceTiming latestInference() { return latestInference; }
    private volatile long vinsPoseStampNanos;
    private volatile long localMapStampNanos;
    private volatile long lastPoseLogNanos;
    boolean isCurrentEvidence(FrameEvidence evidence) {
        return !closed && evidence!=null && evidence.generation==vinsGeneration.get();
    }

    void updateVinsPose(VinsMono.Pose pose) {
        if (pose != null && pose.initialized) {
            vinsPose = pose;
            vinsPoseStampNanos = System.nanoTime();
            vinsPoseHistory.add(pose);
            long now = SystemClock.elapsedRealtimeNanos();
            if (now - lastPoseLogNanos >= TimeUnit.SECONDS.toNanos(2)) {
                lastPoseLogNanos = now;
                Log.i(TAG, String.format(Locale.US,
                        "VINS pose t=%.3f xyz=[%.3f %.3f %.3f] ego_yaw=%.2fdeg",
                        pose.timestamp, pose.x, pose.y, pose.z,
                        Math.toDegrees(pose.egoRightAxisYawRadians())));
            }
        }
    }

    /** A restarted VINS instance defines a new world frame; old poses/maps are invalid. */
    void resetVinsState() {
        NavigationRecording.safe(() -> com.elabrador.mobilenavigation.archive.NavigationArchive.event("vins_map_reset", NavigationRecording.j("previous_generation",vinsGeneration.get())));
        vinsGeneration.incrementAndGet();
        synchronized (inputQueueLock) { queuedInference = null; }
        vinsPoseHistory.clear();
        vinsPose = null;
        vinsPoseStampNanos = 0L;
        localMapStampNanos = 0L;
        latestOctomap = null;
        latestResult = null;
        if (!closed) {
            try {
                mapExecutor.execute(() -> {
                    if (octomapHandle != 0L) NativeOctomap.nativeClear(octomapHandle);
                    localMapStabilizer.clear();
                    latestOctomap = null;
                    latestResult = null;
                });
            } catch (RejectedExecutionException ignored) {
                // close() already owns resource cleanup.
            }
        }
    }

    private volatile String modelPreparationStatus = USE_SWINL ? "正在加载 Swin-L 语义模型" : null;
    private volatile PhoneSemanticState phoneSemanticState = PhoneSemanticState.LOADING;

    PhoneSemanticState phoneSemanticState() { return phoneSemanticState; }

    void selectSwinlCamera(boolean phone) {
        if (!USE_SWINL || closed || wantsPhoneSwinl == phone) return;
        wantsPhoneSwinl = phone;
        if (phone) phoneSemanticState = PhoneSemanticState.LOADING;
        modelPreparationStatus = "正在加载 " + (phone ? phoneModel.label : "Swin-L") + " 语义模型";
        enqueueSwinlPreparation();
    }

    void retryPhoneSwinl() {
        if (!USE_SWINL || closed || !wantsPhoneSwinl || phoneSemanticState != PhoneSemanticState.FAILED) return;
        phoneSemanticState = PhoneSemanticState.RETRYING;
        enqueueSwinlPreparation();
    }

    private void enqueueSwinlPreparation() {
        try {
            executor.execute(() -> {
                try {
                    prepareSwinlWithRetry();
                } catch (Exception error) {
                    if (!closed) listener.onError(errorMessage(error));
                }
            });
        } catch (RejectedExecutionException ignored) {
            // The inference worker is closing.
        }
    }

    private boolean swinlReady(boolean phone) {
        return wantsPhoneSwinl == phone && swinlEngine != null && phoneSwinlLoaded == phone;
    }

    private void prepareSwinlWithRetry() throws Exception {
        boolean phone = wantsPhoneSwinl;
        try {
            prepareCurrentSwinl(phone);
        } catch (Exception initialError) {
            if (!phone) throw initialError;
            if (closed || !wantsPhoneSwinl) return;
            recordPhoneSwinlFailure(initialError, true);
            phoneSemanticState = PhoneSemanticState.RETRYING;
            modelPreparationStatus = "正在重连手机语义模型";
            listener.onStatus(modelPreparationStatus);
            Thread.sleep(750);
            if (closed || !wantsPhoneSwinl) return;
            try {
                prepareCurrentSwinl(true);
            } catch (Exception retryError) {
                if (closed || !wantsPhoneSwinl) return;
                recordPhoneSwinlFailure(retryError, false);
                phoneSemanticState = PhoneSemanticState.FAILED;
                modelPreparationStatus = phoneModel.label + " 语义模型准备失败";
                throw retryError;
            }
        }
    }

    private void recordPhoneSwinlFailure(Exception error, boolean retrying) {
        Log.w(TAG, "Phone Swin-S preparation failed; retrying=" + retrying, error);
        NavigationArchive.event("phone_semantic_preparation_failed", NavigationRecording.j(
                "phase", phoneSemanticState.name(), "error", errorMessage(error), "retrying", retrying));
    }

    private void prepareCurrentSwinl(boolean phone) throws Exception {
        if (closed || wantsPhoneSwinl != phone || swinlReady(phone)) return;
        long queued = SystemClock.elapsedRealtime();
        ModelPreparation.prepare(() -> !closed && wantsPhoneSwinl == phone, () -> {
            prepareExclusive(phone, SystemClock.elapsedRealtime() - queued);
            return null;
        });
    }

    private void prepareExclusive(boolean phone, long waitMs) throws Exception {
        if (closed || wantsPhoneSwinl != phone || swinlReady(phone)) return;
        closeSwinl();
        if (phone) phoneSemanticState = PhoneSemanticState.LOADING;
        SwinlNpuEngine.Model selected = SwinlNpuEngine.selectModel(phone);
        String modelName = selected.label;
        modelPreparationStatus = "正在加载 " + modelName + " 语义模型";
        listener.onStatus(modelPreparationStatus);
        String startingSession = NavigationArchive.activeSessionId();
        long loadStarted = SystemClock.elapsedRealtimeNanos();
        SwinlNpuEngine engine = SwinlNpuEngine.open(context, selected);
        long loadNs = SystemClock.elapsedRealtimeNanos() - loadStarted;
        if (closed || wantsPhoneSwinl != phone) {
            engine.close();
            return;
        }
        modelPreparationStatus = "正在预热 " + modelName + "，等待首张局部地图";
        if (phone) phoneSemanticState = PhoneSemanticState.WARMING;
        listener.onStatus(modelPreparationStatus);
        try {
            engine.infer();
            Log.i(TAG, "SWIN_WARMUP asset=" + selected.asset + " classes=" + selected.classes
                    + " load_ms=" + loadNs / 1_000_000
                    + " model_ms=" + engine.modelNanos / 1_000_000 + " cold_compiles=" + engine.timings[4]);
            // A previous screen may finish compiling while a new archive is recording.
            if (phone && !closed && wantsPhoneSwinl) NavigationArchive.event("phone_semantic_warmup", NavigationRecording.j(
                    "started_elapsed_ms", loadStarted / 1_000_000, "wait_ms", waitMs,
                    "started_in_current_session", startingSession != null && startingSession.equals(NavigationArchive.activeSessionId()),
                    "model_asset", selected.asset, "class_count", selected.classes,
                    "load_ns", loadNs, "model_ms", engine.modelNanos / 1_000_000,
                    "cache_hits", engine.timings[3], "compile_ms", engine.timings[0] / 1_000_000,
                    "cold_compiles", engine.timings[4]));
        } catch (RuntimeException error) {
            if (phone) {
                engine.close();
                throw error;
            }
            Log.w(TAG, "Swin-L warm-up failed; retrying with a camera frame", error);
        }
        if (closed || wantsPhoneSwinl != phone) {
            engine.close();
            return;
        }
        phoneSwinlLoaded = phone;
        swinlEngine = engine;
        if (phone) phoneSemanticState = PhoneSemanticState.READY;
        modelPreparationStatus = null;
    }

    private final SwinlNpuEngine.Model phoneModel;
    private final boolean startPhoneSemanticBeforeDepth;

    int phoneWarmupStep() {
        return phoneSemanticState == PhoneSemanticState.WARMING
                ? NativeSwinlPlan.nativeWarmupStep() : 0;
    }

    String phoneModelLabel() { return phoneModel.label; }
    boolean startsPhoneSemanticBeforeDepth() { return startPhoneSemanticBeforeDepth; }

    SemanticSegmenter(Context context, Listener listener) {
        this.context = context.getApplicationContext();
        this.listener = listener;
        phoneModel = SwinlNpuEngine.selectModel(true);
        startPhoneSemanticBeforeDepth = !(BuildConfig.DEBUG && new File(this.context.getFilesDir(), "phone-swin-s-serial").isFile());
    }

    void initialize() {
        executor.execute(() -> {
            try {
                listener.onStatus("正在准备" + BuildConfig.SEMANTIC_MODEL_DESCRIPTION);
                mapExecutor.submit(() -> {
                    if(!closed)octomapHandle=NativeOctomap.nativeCreate(OCTOMAP_RESOLUTION_METERS);
                }).get();
                if (octomapHandle == 0L) {
                    throw new IllegalStateException("无法创建原生 OctoMap");
                }
                File model = USE_SWINL ? null : prepareModelFile();
                if (USE_SWINL) {
                    prepareSwinlWithRetry();
                    backend = "MediaTek-MDLA-SwinL-FP16";
                } else if (USE_NEURON) {
                    listener.onStatus("正在加载 " + BuildConfig.SEMANTIC_MODEL_NAME
                            + "（MediaTek Neuron NPU）");
                    neuronHandle = NativeNeuronShim.nativeCreate(model.getAbsolutePath(), true);
                    if (neuronHandle == 0L) {
                        throw new IllegalStateException("MediaTek Neuron NPU 模型创建失败");
                    }
                    backend = "MediaTek-Neuron-FP16";
                } else if (USE_PIDNET) {
                    listener.onStatus("正在加载 " + BuildConfig.SEMANTIC_MODEL_NAME
                            + "（LiteRT GPU）");
                    GpuDelegate.Options delegateOptions = new GpuDelegate.Options();
                    delegateOptions.setPrecisionLossAllowed(true);
                    GpuDelegate gpuDelegate = new GpuDelegate(delegateOptions);
                    Interpreter.Options options = new Interpreter.Options();
                    options.addDelegate(gpuDelegate);
                    liteRtGpuDelegate = gpuDelegate;
                    liteRtInterpreter = new Interpreter(model, options);
                    backend = "LiteRT-GPU-FP16";
                } else {
                    initializeOnnx(model);
                }
                Log.i(TAG, "model ready backend=" + backend
                        + " input=" + MODEL_WIDTH + "x" + MODEL_HEIGHT
                        + " output=" + OUTPUT_WIDTH + "x" + OUTPUT_HEIGHT
                        + " bytes=" + (USE_SWINL ? MODEL_BYTES : model.length()));
                listener.onStatus(BuildConfig.SEMANTIC_MODEL_NAME + " 已加载（"
                        + backend + "），等待彩色帧");
            } catch (Exception error) {
                if (closed) return;
                if (USE_SWINL) modelPreparationStatus = (wantsPhoneSwinl ? phoneModel.label : "Swin-L") + " 语义模型准备失败";
                Log.e(TAG, "model init failed", error);
                listener.onError(errorMessage(error));
            }
        });
    }

    String modelPreparationStatus() {
        return modelPreparationStatus;
    }

    void submitRgb(byte[] rgb, int width, int height, int stride,
                   byte[] depth, int depthWidth, int depthHeight, int depthStride,
                   float depthUnits, Intrinsic intrinsic, double frameTimestampSeconds, InferenceCapture recordingCapture,
                   NavigationRecording.CameraSegment recordingSegment) {
        if (!isModelReady() || closed) {
            return;
        }
        long generation = vinsGeneration.get();
        final FrameEvidence evidence=new FrameEvidence(frameTimestampSeconds,generation,
                System.currentTimeMillis(),SystemClock.elapsedRealtime(), recordingSegment);
        enqueueInference(() -> {
            try {
                if (closed || generation != vinsGeneration.get()) return;
                if (USE_SWINL && !SemanticObservationPolicy.usable(evidence,SystemClock.elapsedRealtime())) {
                    NavigationAudit.log("SEMANTIC_INPUT_DROP frame=" + frameTimestampSeconds
                            + " reason=capture_expired_before_inference");
                    return;
                }
                com.elabrador.mobilenavigation.archive.NavigationArchive.trackProcessing(evidence.recordingSessionId,evidence.inferenceId,"semantic_inference");
                InferenceInputRecorder.offer(rgb,width,height,stride,depth,depthWidth,depthHeight,depthStride,depthUnits,recordingCapture,evidence);
                Result result = runInference(rgb, width, height, stride, depth,
                        depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                        frameTimestampSeconds, generation, evidence);
                if (result != null && generation == vinsGeneration.get() && !closed) {
                    NavigationRecording.safe(() -> com.elabrador.mobilenavigation.archive.NavigationArchive.eventFor(evidence.recordingSessionId,"inference_result_use",NavigationRecording.j("inference_id",evidence.inferenceId,"status","published_to_navigation")));
                    latestResult = result;
                    listener.onResult(result);
                }
            } catch (Exception error) {
                NavigationRecording.safe(() -> com.elabrador.mobilenavigation.archive.NavigationArchive.eventFor(evidence.recordingSessionId,"inference_failed",NavigationRecording.j("inference_id",evidence.inferenceId,"error",error.toString())));
                Log.e(TAG, "inference failed", error);
                if (generation == vinsGeneration.get() && !closed) {
                    listener.onError(errorMessage(error));
                }
            } finally {
                com.elabrador.mobilenavigation.archive.NavigationArchive.completeProcessing(evidence.recordingSessionId,evidence.inferenceId);
            }
        });
    }

    interface GlassesPlanListener {
        void onResult(GlassesSemanticMap.Projection projection, long modelMillis, long planNanos);
    }

    private GlassesSemanticMap glassesMap;
    private volatile GlassesSemanticMap.View glassesView;
    private final AtomicBoolean glassesProjectionQueued = new AtomicBoolean();
    private long lastPhoneProjectionRequestMillis;
    private final AtomicBoolean phoneMapUpdatePending = new AtomicBoolean();
    private volatile PhoneCloud pendingPhoneCloud;

    private static final class PhoneCloud {
        final GlassesSemanticMap.View capture;
        final PhoneVisualInertialTracker tracker;
        final long generation;
        final long modelMillis;
        final SemanticPointCloud.Data cloud;
        final int[] colors;
        final float[] groundFitPoints;
        final SourceGroundConfidence.Plane plane;

        PhoneCloud(GlassesSemanticMap.View capture, PhoneVisualInertialTracker tracker, long generation,
                   long modelMillis, SemanticPointCloud.Data cloud, int[] colors, float[] groundFitPoints, SourceGroundConfidence.Plane plane) {
            this.capture = capture;
            this.tracker = tracker;
            this.generation = generation;
            this.modelMillis = modelMillis;
            this.cloud = cloud;
            this.colors = colors;
            this.groundFitPoints = groundFitPoints;
            this.plane = plane;
        }
    }

    boolean canAcceptGlassesFrame(boolean phoneCamera) {
        // Phone depth already delivers a bounded stream. While Swin-S is running its
        // newest matched RGB/depth observation may replace the one waiting in the queue.
        return USE_SWINL && !closed && swinlReady(phoneCamera) && (phoneCamera || !inferencePending.get());
    }

    void updateGlassesView(GlassesSemanticMap.View view, GlassesPlanListener callback) {
        glassesView = view;
        if (closed) return;
        if (view == null || view.getPose() == null || !view.getNavigationActive()) {
            PhoneCloud pending = pendingPhoneCloud;
            if (pending != null && !phoneCaptureCurrent(pending.capture, pending.tracker, pending.generation)) {
                try {
                    mapExecutor.execute(() -> {
                        if (pendingPhoneCloud == pending) pendingPhoneCloud = null;
                    });
                } catch (RejectedExecutionException ignored) {
                    // The map worker is closing.
                }
            }
            return;
        }
        long now = SystemClock.elapsedRealtime();
        if (view.getPhoneCamera() && pendingPhoneCloud == null && now - lastPhoneProjectionRequestMillis < 150L) return;
        if (!glassesProjectionQueued.compareAndSet(false, true)) return;
        if (view.getPhoneCamera()) lastPhoneProjectionRequestMillis = now;
        try {
            mapExecutor.execute(() -> {
                glassesProjectionQueued.set(false);
                try {
                    long modelMillis = view.getPhoneCamera() ? insertWaitingPhoneCloud() : -1;
                    publishGlassesProjection(callback, modelMillis);
                } catch (Exception error) {
                    Log.e(TAG, "Glasses map projection failed", error);
                } finally {
                    if (glassesMap != null) glassesMap.finishPhoneSnapshot();
                }
            });
        } catch (RejectedExecutionException ignored) {
            glassesProjectionQueued.set(false);
        }
    }

    void clearGlassesMap() {
        glassesView = null;
        if (closed) return;
        try {
            mapExecutor.execute(() -> {
                pendingPhoneCloud = null;
                if (glassesMap != null) glassesMap.reset();
            });
        } catch (RejectedExecutionException ignored) {
            // The map worker is closing.
        }
    }

    void submitGlassesFrame(byte[] rgb, float[] depth, float focalPx, float focalY, float cx, float cy, GlassesSemanticMap.View capture,
                            GlassesPlanListener callback, PhoneVisualInertialTracker tracker, long captureGeneration) {
        submitGlassesFrame(rgb, null, CompletableFuture.completedFuture(depth), focalPx, focalY, cx, cy,
                capture, callback, tracker, captureGeneration);
    }

    void submitGlassesFrame(byte[] submittedRgb, int[] phoneArgb, CompletableFuture<float[]> depthInput, float focalPx, float focalY,
                            float cx, float cy, GlassesSemanticMap.View capture, GlassesPlanListener callback,
                            PhoneVisualInertialTracker tracker, long captureGeneration) {
        boolean phone = capture.getPhoneCamera();
        if (!canAcceptGlassesFrame(phone) || (!phone && capture.getPose() == null) ||
                !capture.getEvidence().fresh(SystemClock.elapsedRealtime())) return;
        long admittedAt = SystemClock.elapsedRealtimeNanos();
        enqueueInference(() -> {
            FrameEvidence evidence = capture.getEvidence();
            if (closed || !swinlReady(phone) || !evidence.fresh(SystemClock.elapsedRealtime()) ||
                    !(phone ? phoneCaptureCurrent(capture, tracker, captureGeneration) : matchesGlassesView(capture))) return;
            try {
                SwinlNpuEngine engine = swinlEngine;
                int width = MonocularDepth.WIDTH, height = MonocularDepth.HEIGHT;
                long preprocessStarted = SystemClock.elapsedRealtimeNanos();
                // Pack only the selected exposure, off the preview/UI thread.
                byte[] rgb = submittedRgb != null ? submittedRgb : packPhoneRgb(phoneArgb);
                engine.prepareRgb(rgb, width * 3, 0, 0, width, height);
                long preprocessNs = SystemClock.elapsedRealtimeNanos() - preprocessStarted;
                if (phone) {
                    Log.d(TAG, "phone_semantic_begin age_ms=" + evidence.ageMillis(SystemClock.elapsedRealtime()));
                    NavigationArchive.trackProcessing(evidence.recordingSessionId, evidence.inferenceId, "phone_semantic_inference");
                    NavigationRecording.safe(() -> {
                        JSONObject start = NavigationRecording.evidence(evidence);
                        NavigationRecording.put(start, "capture_to_admit_ns", evidence.captureNanos > 0
                                ? admittedAt - evidence.captureNanos : -1L);
                        NavigationRecording.put(start, "waiting_for_model_ns", preprocessStarted - admittedAt);
                        NavigationRecording.put(start, "route_revision", capture.getRouteRevision());
                        NavigationArchive.eventFor(evidence.recordingSessionId, "phone_semantic_started", start);
                        depthInput.thenAccept(depth -> {
                            if (depth != null) InferenceInputRecorder.offerPhone(rgb, depth, focalPx, focalY, cx, cy, evidence);
                        });
                    });
                }
                // Only prepare the frame actually admitted to inference. Never run
                // this on the camera, obstacle-depth or VINS thread.
                CompletableFuture<SourceGroundConfidence.Plane> plane = phone
                        ? depthInput.thenApplyAsync(depth -> {
                            if (depth == null || closed || !tracker.isCurrentGeneration(captureGeneration)) return null;
                            float[] fit = SourceGroundConfidence.depthFitPoints(depth, width, height, focalPx, focalY, cx, cy);
                            return SourceGroundConfidence.fitPlane(fit, java.util.concurrent.ThreadLocalRandom.current(), true);
                        }, phoneGeometry)
                        : null;
                engine.infer();
                long modelMillis = millis(engine.modelNanos);
                if (phone) {
                    NavigationSemanticLabels.toMapillary(engine.mask, maskBuffer);
                    final int[] labels = maskBuffer;
                    NavigationRecording.safe(() -> {
                        NavigationRecording.semantic(labels, engine.confidence, OUTPUT_WIDTH, OUTPUT_HEIGHT, evidence);
                        JSONObject timing = NavigationRecording.evidence(evidence);
                        NavigationRecording.put(timing, "model_ms", modelMillis);
                        NavigationRecording.put(timing, "preprocess_ns", preprocessNs);
                        NavigationRecording.put(timing, "model_ns", engine.modelNanos);
                        NavigationRecording.put(timing, "decode_ns", engine.decodeNanos);
                        NavigationRecording.put(timing, "model_asset", phoneModel.asset);
                        NavigationRecording.put(timing, "class_count", phoneModel.classes);
                        NavigationArchive.eventFor(evidence.recordingSessionId, "phone_semantic_completed", timing);
                    });
                    float[] depth;
                    try {
                        depth = depthInput.get(1, TimeUnit.SECONDS);
                    } catch (java.util.concurrent.TimeoutException error) {
                        phoneMapStatus(capture, "depth_wait_timeout");
                        return;
                    }
                    if (depth != null) {
                        queuePhoneMapUpdate(depth, focalPx, focalY, cx, cy, capture, callback, modelMillis,
                                labels, engine.confidence, tracker, captureGeneration, plane);
                    } else {
                        phoneMapStatus(capture, "no_valid_depth");
                    }
                } else {
                    float[] depth = depthInput.getNow(null);
                    if (depth == null) return;
                    NavigationSemanticLabels.toMapillary(engine.mask, maskBuffer);
                    mapExecutor.submit(() -> {
                        insertMonocularMap(depth, focalPx, focalY, cx, cy, capture, callback, modelMillis,
                                maskBuffer, engine.confidence);
                        return null;
                    }).get();
                }
            } catch (Exception error) {
                if (phone) {
                    JSONObject problem = NavigationRecording.evidence(evidence);
                    NavigationRecording.put(problem, "error", error.toString());
                    NavigationArchive.problemFor(evidence.recordingSessionId, "phone_semantic_failed", problem);
                }
                Log.e(TAG, "Glasses semantic mapping failed", error);
                if (!closed) listener.onError(errorMessage(error));
            } finally {
                if (phone) NavigationArchive.completeProcessing(evidence.recordingSessionId, evidence.inferenceId);
            }
        });
    }

    static SourceGroundConfidence.Plane completedPlane(CompletableFuture<SourceGroundConfidence.Plane> task) {
        try {
            return task.getNow(null);
        } catch (java.util.concurrent.CompletionException | java.util.concurrent.CancellationException ignored) {
            return null;
        }
    }

    static byte[] packPhoneRgb(int[] argb) {
        byte[] rgb = new byte[argb.length * 3];
        int j = 0;
        for (int color : argb) {
            rgb[j++] = (byte)(color >>> 16);
            rgb[j++] = (byte)(color >>> 8);
            rgb[j++] = (byte)color;
        }
        return rgb;
    }

    private void queuePhoneMapUpdate(float[] depth, float focalPx, float focalY, float cx, float cy,
                                     GlassesSemanticMap.View capture, GlassesPlanListener callback,
                                     long modelMillis, int[] mask, float[] confidence,
                                     PhoneVisualInertialTracker tracker, long captureGeneration,
                                     CompletableFuture<SourceGroundConfidence.Plane> planeFuture) {
        if (!phoneCaptureCurrent(capture, tracker, captureGeneration)) {
            phoneMapStatus(capture, "capture_or_tracking_no_longer_current");
            return;
        }
        if (!phoneMapUpdatePending.compareAndSet(false, true)) {
            phoneMapStatus(capture, "map_worker_busy");
            return;
        }
        long queuedAt = SystemClock.elapsedRealtimeNanos();
        int[] frozenMask = mask.clone();
        float[] frozenConfidence = confidence.clone();
        try {
            mapExecutor.execute(() -> {
                try {
                    if (!phoneCaptureCurrent(capture, tracker, captureGeneration)) {
                        phoneMapStatus(capture, "capture_or_tracking_no_longer_current");
                        return;
                    }
                    int[] colors = MapillaryMetadata.colors(context);
                    long workerAt = SystemClock.elapsedRealtimeNanos();
                    // The old synchronous calculation remains the fallback if the
                    // background fit was late or failed. Never delay a new map.
                    SourceGroundConfidence.Plane plane = completedPlane(planeFuture);
                    PhoneMapGeometry geometry = PhoneMapGeometry.build(depth, focalPx, focalY, cx, cy,
                            frozenMask, frozenConfidence, OUTPUT_WIDTH, OUTPUT_HEIGHT, colors, plane == null);
                    SemanticPointCloud.Data cloud = geometry.cloud;
                    if (cloud.confidence.length == 0) {
                        phoneMapStatus(capture, "no_valid_depth");
                        return;
                    }
                    float[] fitPoints = geometry.fitPoints;
                    long previousModelMillis = insertWaitingPhoneCloud();
                    if (!phoneCaptureCurrent(capture, tracker, captureGeneration)) return;
                    PhoneCloud next = new PhoneCloud(capture, tracker, captureGeneration,
                            modelMillis, cloud, colors, fitPoints, plane);
                    long projectedAt = SystemClock.elapsedRealtimeNanos();
                    GlassesPose pose = findPhoneCloudPose(next);
                    FrameEvidence measured = capture.getEvidence();
                    if (measured.recordingSessionId != null) NavigationRecording.safe(() ->
                        NavigationRecording.cameraEvent(measured.recordingSegment, "phone_map_queue_timing",
                            NavigationRecording.j("inference_id", measured.inferenceId, "queued_ns", workerAt - queuedAt,
                                "cloud_ns", projectedAt - workerAt, "pose_available", pose != null)));
                    if (pose != null) {
                        boolean inserted = insertPhoneCloud(next, pose);
                        if (inserted || previousModelMillis >= 0) {
                            publishGlassesProjection(callback, inserted ? modelMillis : previousModelMillis);
                        }
                    } else {
                        // Match the ROS TF message filter's single waiting slot.
                        if (pendingPhoneCloud != null) phoneMapStatus(pendingPhoneCloud.capture, "replaced_waiting_for_pose");
                        pendingPhoneCloud = next;
                        phoneMapStatus(capture, "waiting_for_capture_pose");
                        Log.d(TAG, "phone_cloud_waiting_pose capture_ms=" + capture.getEvidence().captureElapsedMillis);
                        FrameEvidence evidence = capture.getEvidence();
                        if (evidence.recordingSessionId != null)
                            NavigationArchive.eventFor(evidence.recordingSessionId, "phone_cloud_waiting_pose",
                                    NavigationRecording.evidence(evidence));
                        long resolvedModelMillis = insertWaitingPhoneCloud();
                        if (resolvedModelMillis >= 0 || previousModelMillis >= 0) {
                            publishGlassesProjection(callback,
                                    resolvedModelMillis >= 0 ? resolvedModelMillis : previousModelMillis);
                        }
                    }
                } catch (Exception error) {
                    Log.e(TAG, "Phone semantic mapping failed", error);
                    if (!closed) listener.onError(errorMessage(error));
                } finally {
                    if (glassesMap != null) glassesMap.finishPhoneSnapshot();
                    phoneMapUpdatePending.set(false);
                }
            });
        } catch (RejectedExecutionException ignored) {
            phoneMapUpdatePending.set(false);
        }
    }

    private long insertWaitingPhoneCloud() throws Exception {
        PhoneCloud pending = pendingPhoneCloud;
        if (pending == null) return -1;
        if (!phoneCaptureCurrent(pending.capture, pending.tracker, pending.generation)) {
            phoneMapStatus(pending.capture, "capture_or_tracking_no_longer_current");
            pendingPhoneCloud = null;
            return -1;
        }
        GlassesPose pose = findPhoneCloudPose(pending);
        if (pose == null) return -1;
        pendingPhoneCloud = null;
        if (!insertPhoneCloud(pending, pose)) return -1;
        Log.d(TAG, "phone_cloud_pose_arrived capture_ms=" + pending.capture.getEvidence().captureElapsedMillis);
        return pending.modelMillis;
    }

    private boolean phoneCaptureCurrent(GlassesSemanticMap.View capture,
                                        PhoneVisualInertialTracker tracker, long generation) {
        GlassesSemanticMap.View current = glassesView;
        return !closed && current != null && current.getPhoneCamera() && current.getNavigationActive()
                && current.getEvidence().generation == capture.getEvidence().generation
                && tracker != null && tracker.isCurrentGeneration(generation)
                && SemanticObservationPolicy.usable(capture.getEvidence(), SystemClock.elapsedRealtime());
    }

    private GlassesPose findPhoneCloudPose(PhoneCloud input) {
        return input.tracker.poseAt(input.capture.getEvidence().captureElapsedMillis, input.generation);
    }

    private boolean insertPhoneCloud(PhoneCloud input, GlassesPose pose) {
        FrameEvidence evidence = input.capture.getEvidence();
        if (!phoneCaptureCurrent(input.capture, input.tracker, input.generation)) return false;
        GlassesSemanticMap.View matched = input.capture.copy(evidence, pose, input.capture.getHeading(),
                input.capture.getRouteBearing(), true, null, true,
                input.capture.getPoseReceivedAt(), input.capture.getRouteBearingAt(), input.capture.getRouteRevision());
        if (glassesMap == null) glassesMap = new GlassesSemanticMap(context, OCTOMAP_RESOLUTION_METERS);
        boolean inserted = glassesMap.insert(matched, input.cloud, input.colors, input.groundFitPoints, input.plane, true);
        phoneMapStatus(input.capture, inserted ? "inserted" : "empty_map_update");
        return inserted;
    }

    private static void phoneMapStatus(GlassesSemanticMap.View capture, String status) {
        FrameEvidence evidence = capture.getEvidence();
        if (evidence.recordingSessionId == null) return;
        JSONObject data = NavigationRecording.evidence(evidence);
        NavigationRecording.put(data, "status", status);
        NavigationArchive.eventFor(evidence.recordingSessionId, "inference_result_use", data);
    }

    private void insertMonocularMap(float[] depth, float focalPx, float focalY, float cx, float cy,
                                    GlassesSemanticMap.View capture, GlassesPlanListener callback,
                                    long modelMillis, int[] mask, float[] confidence) throws Exception {
        FrameEvidence evidence = capture.getEvidence();
        if (closed || !matchesGlassesView(capture) ||
                !SemanticObservationPolicy.usable(evidence, SystemClock.elapsedRealtime())) return;
        int[] colors = MapillaryMetadata.colors(context);
        SemanticPointCloud.Data cloud = GlassesCamera.INSTANCE.semanticCloud(depth, focalPx,
                mask, confidence, OUTPUT_WIDTH, OUTPUT_HEIGHT, colors, focalY, cx, cy);
        if (closed || !matchesGlassesView(capture)) return;
        if (glassesMap == null) glassesMap = new GlassesSemanticMap(context, OCTOMAP_RESOLUTION_METERS);
        if (glassesMap.insert(capture, cloud, colors, null)) {
            publishGlassesProjection(callback, modelMillis);
        }
    }

    private boolean matchesGlassesView(GlassesSemanticMap.View capture) {
        GlassesSemanticMap.View current = glassesView;
        if (current == null || current.getEvidence().generation != capture.getEvidence().generation) return false;
        // The phone clears its current view pose on a VINS timestamp restart.
        GlassesPose currentPose = current.getPose();
        if (currentPose == null) return !capture.getPhoneCamera();
        return currentPose.getGeneration() == capture.getPose().getGeneration();
    }

    // Only the map worker accesses this pair. A pose task queued behind a fusion
    // may find that the exact same view was already projected by the fusion.
    private GlassesSemanticMap.View lastProjectedView;
    private FrameEvidence lastProjectedCapture;

    private void publishGlassesProjection(GlassesPlanListener callback, long modelMillis) throws Exception {
        GlassesSemanticMap.View view = glassesView;
        if (closed || glassesMap == null || view == null) return;
        if (view.getPhoneCamera() && view == lastProjectedView &&
                lastProjectedCapture == glassesMap.currentEvidence()) return;
        long start = SystemClock.elapsedRealtimeNanos();
        GlassesSemanticMap.Projection result = glassesMap.project(view);
        if (!closed && result != null) {
            callback.onResult(result, modelMillis, SystemClock.elapsedRealtimeNanos() - start);
            lastProjectedView = view;
            lastProjectedCapture = result.getCapture();
        }
    }

    // Both camera sources share one Swin engine, with at most one owned frame waiting.
    private void enqueueInference(Runnable inference) {
        synchronized (inputQueueLock) {
            if (closed) return;
            queuedInference = inference;
            if (!inferencePending.compareAndSet(false, true)) return;
            try {
                executor.execute(() -> {
                    while (true) {
                        Runnable next;
                        synchronized (inputQueueLock) {
                            next = queuedInference;
                            queuedInference = null;
                            if (next == null || closed) {
                                inferencePending.set(false);
                                return;
                            }
                        }
                        next.run();
                    }
                });
            } catch (RejectedExecutionException ignored) {
                queuedInference = null;
                inferencePending.set(false);
            }
        }
    }

    boolean canAcceptFrame() {
        synchronized (inputQueueLock) {
            return !closed
                && isModelReady(); // submitRgb replaces the single pending owned RGB/depth pair.
        }
    }

    private boolean isModelReady() {
        if (USE_SWINL) return swinlReady(false);
        if (USE_NEURON) return neuronHandle != 0L;
        return USE_PIDNET ? liteRtInterpreter != null : session != null;
    }

    private Result runInference(byte[] rgb, int width, int height, int stride,
                                byte[] depth, int depthWidth, int depthHeight, int depthStride,
                                float depthUnits, Intrinsic intrinsic,
                                double frameTimestampSeconds, long generation, FrameEvidence evidence) throws Exception {
        long started = SystemClock.elapsedRealtimeNanos();
        int[] crop = (USE_PIDNET || USE_SWINL)
                ? new int[]{0, 0, width, height}
                : modelAspectCrop(width, height, MODEL_WIDTH, MODEL_HEIGHT);
        int xOffset = crop[0];
        int yOffset = crop[1];
        int cropWidth = crop[2];
        int cropHeight = crop[3];
        if (USE_SWINL) {
            if (!swinlReady(false)) return Result.waiting();
            swinlEngine.prepareRgb(rgb, stride, xOffset, yOffset, cropWidth, cropHeight);
        } else if (USE_PIDNET) {
            preparePidNetInput(rgb, stride, xOffset, yOffset, cropWidth, cropHeight);
        } else {
            prepareMask2FormerInput(rgb, stride, xOffset, yOffset, cropWidth, cropHeight);
        }
        long prepared = SystemClock.elapsedRealtimeNanos();

        if (USE_SWINL) {
            return runSwinlInference(depth, depthWidth, depthHeight, depthStride,
                    depthUnits, intrinsic, frameTimestampSeconds, generation, evidence, crop,
                    started, prepared);
        }
        if (USE_PIDNET) {
            return runPidNetInference(depth, depthWidth, depthHeight, depthStride,
                    depthUnits, intrinsic, frameTimestampSeconds, generation, evidence, crop,
                    started, prepared);
        }

        OrtEnvironment environment = OrtEnvironment.getEnvironment();
        try (OnnxTensor tensor = OnnxTensor.createTensor(
                environment, inputBuffer, new long[]{1, 3, MODEL_HEIGHT, MODEL_WIDTH});
             OrtSession.Result outputs = session.run(
                      Collections.singletonMap("image", tensor))) {
            long inferred = SystemClock.elapsedRealtimeNanos();
            Log.i(TAG, String.format(Locale.US,
                    "inference returned backend=%s elapsed=%.1fms",
                    backend, (inferred - started) / 1_000_000.0));
            int plane = OUTPUT_WIDTH * OUTPUT_HEIGHT;
            OnnxTensor maskTensor = (OnnxTensor) outputs.get(0);
            IntBuffer maskOutput = maskTensor.getIntBuffer();
            LongBuffer longMaskOutput = maskOutput == null ? maskTensor.getLongBuffer() : null;
            FloatBuffer confidenceOutput = ((OnnxTensor) outputs.get(1)).getFloatBuffer();
            if ((maskOutput == null && longMaskOutput == null)
                    || (maskOutput != null && maskOutput.remaining() < plane)
                    || (longMaskOutput != null && longMaskOutput.remaining() < plane)
                    || confidenceOutput == null || confidenceOutput.remaining() < plane) {
                throw new IllegalStateException("Mask2Former 返回了无效的后处理张量");
            }
            int[] mask = maskBuffer;
            float[] confidence = confidenceBuffer;
            if (maskOutput != null) {
                maskOutput.get(mask);
            } else {
                for (int i = 0; i < plane; i++) {
                    mask[i] = (int) longMaskOutput.get();
                }
            }
            confidenceOutput.get(confidence);
            long decoded = SystemClock.elapsedRealtimeNanos();
            return finishInference(mask, confidence, OUTPUT_WIDTH, OUTPUT_HEIGHT,
                    depth, depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                    frameTimestampSeconds, generation, evidence, crop, started, prepared, inferred,
                    decoded);
        }
    }

    private Result runSwinlInference(byte[] depth, int depthWidth, int depthHeight,
                                     int depthStride, float depthUnits, Intrinsic intrinsic,
                                     double frameTimestampSeconds, long generation, FrameEvidence evidence,
                                     int[] crop, long started, long prepared) throws Exception {
        SwinlNpuEngine engine = swinlEngine;
        if (engine == null) throw new IllegalStateException("Swin-L MDLA 尚未初始化");
        engine.infer();
        long inferred = prepared + engine.modelNanos;
        long decoded = SystemClock.elapsedRealtimeNanos();
        NavigationSemanticLabels.toMapillary(engine.mask, maskBuffer);
        System.arraycopy(engine.confidence, 0, confidenceBuffer, 0, confidenceBuffer.length);
        latestInference=new InferenceTiming(evidence,prepared-started,engine.modelNanos,
                SystemClock.elapsedRealtimeNanos()-inferred,0);
        listener.onInference(latestInference);
        NavigationAudit.log(String.format(Locale.US,
                "SWIN_INFERENCE_AUDIT frame=%.6f generation=%d prep_ms=%.3f model_ms=%.3f decode_ms=%.3f capture_age_ms=%d cache_hits=%d cold_compiles=%d",
                evidence.cameraSeconds,generation,(prepared-started)/1e6,engine.modelNanos/1e6,
                latestInference.decodeNanos/1e6,evidence.ageMillis(SystemClock.elapsedRealtime()),
                engine.timings[3],engine.timings[4]));
        Log.i(TAG, String.format(Locale.US,
                "inference returned backend=%s elapsed=%.1fms compile=%.1fms compute=%.1fms",
                backend, (decoded - started) / 1_000_000.0,
                engine.timings[0] / 1_000_000.0, engine.timings[1] / 1_000_000.0));
        // All tree operations, including reset/destroy, belong to mapExecutor.
        // Wait for this frame without allowing a second mutable output owner.
        return mapExecutor.submit(() -> finishInference(maskBuffer, confidenceBuffer, OUTPUT_WIDTH, OUTPUT_HEIGHT,
                depth, depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                frameTimestampSeconds, generation, evidence, crop, started, prepared,
                inferred, decoded)).get();
    }

    private void initializeOnnx(File model) throws Exception {
        OrtEnvironment environment = OrtEnvironment.getEnvironment();
        listener.onStatus("正在加载 " + BuildConfig.SEMANTIC_MODEL_NAME + "（WebGPU）");
        try {
            if (!OrtEnvironment.getAvailableProviders().contains(OrtProvider.WEBGPU)) {
                throw new IllegalStateException("WebGPU provider unavailable");
            }
            try (OrtSession.SessionOptions options = webGpuOptions()) {
                session = environment.createSession(model.getAbsolutePath(), options);
                backend = "WebGPU";
            }
        } catch (Exception webGpuError) {
            Log.w(TAG, "WebGPU session unavailable; falling back to XNNPACK", webGpuError);
            listener.onStatus("WebGPU 不兼容，正在回退 XNNPACK");
            try (OrtSession.SessionOptions options = xnnpackOptions()) {
                session = environment.createSession(model.getAbsolutePath(), options);
                backend = "XNNPACK-" + INFERENCE_THREADS + "T";
            } catch (Exception xnnpackError) {
                Log.w(TAG, "XNNPACK session unavailable; falling back to CPU", xnnpackError);
                listener.onStatus("XNNPACK 不兼容此模型，正在回退 CPU");
                try (OrtSession.SessionOptions options = cpuOptions()) {
                    session = environment.createSession(model.getAbsolutePath(), options);
                    backend = "CPU";
                }
            }
        }
    }

    private void prepareMask2FormerInput(byte[] rgb, int stride, int xOffset, int yOffset,
                                         int cropWidth, int cropHeight) {
        FloatBuffer input = inputBuffer;
        input.clear();
        int plane = MODEL_WIDTH * MODEL_HEIGHT;
        for (int y = 0; y < MODEL_HEIGHT; y++) {
            int sourceY = yOffset + Math.min(cropHeight - 1,
                    y * cropHeight / MODEL_HEIGHT);
            for (int x = 0; x < MODEL_WIDTH; x++) {
                int sourceX = xOffset + Math.min(cropWidth - 1,
                        x * cropWidth / MODEL_WIDTH);
                int source = sourceY * stride + sourceX * 3;
                int pixel = y * MODEL_WIDTH + x;
                input.put(pixel, rgb[source] & 0xff);
                input.put(plane + pixel, rgb[source + 1] & 0xff);
                input.put(plane * 2 + pixel, rgb[source + 2] & 0xff);
            }
        }
        input.position(0);
    }

    private void preparePidNetInput(byte[] rgb, int stride, int xOffset, int yOffset,
                                    int cropWidth, int cropHeight) {
        liteRtInputBytes.position(0);
        NativeOctomap.nativePreparePidNet(rgb, stride, xOffset, yOffset,
                cropWidth, cropHeight, MODEL_WIDTH, MODEL_HEIGHT, liteRtInputBytes);
        liteRtInputBytes.position(0);
    }

    private Result runPidNetInference(byte[] depth, int depthWidth, int depthHeight,
                                      int depthStride, float depthUnits, Intrinsic intrinsic,
                                      double frameTimestampSeconds, long generation, FrameEvidence evidence, int[] crop,
                                      long started, long prepared) throws Exception {
        liteRtInputBytes.position(0);
        liteRtOutputBytes.position(0);
        if (USE_NEURON) {
            long handle = neuronHandle;
            if (handle == 0L) throw new IllegalStateException("PIDNet Neuron 尚未初始化");
            NativeNeuronShim.nativeRunProfiled(handle, liteRtInputBytes, liteRtOutputBytes,
                    neuronTimings);
        } else {
            Interpreter interpreter = liteRtInterpreter;
            if (interpreter == null) throw new IllegalStateException("PIDNet LiteRT 尚未初始化");
            interpreter.run(liteRtInputBytes, liteRtOutputBytes);
        }
        long inferred = SystemClock.elapsedRealtimeNanos();
        int plane = OUTPUT_WIDTH * OUTPUT_HEIGHT;
        liteRtOutputBytes.position(0);
        NativeOctomap.nativeDecodePidNet(liteRtOutputBytes, PIDNET_CLASS_COUNT, plane,
                PIDNET_TO_MAPILLARY, maskBuffer, confidenceBuffer);
        long decoded = SystemClock.elapsedRealtimeNanos();
        if (USE_NEURON && ++neuronFrameCount % 30L == 0L) {
            Log.i(TAG, String.format(Locale.US,
                    "NEURON_STAGES prep=%.3fms upload=%.3fms invoke=%.3fms download=%.3fms "
                            + "decode=%.3fms inference_stage=%.3fms",
                    (prepared - started) / 1_000_000.0,
                    neuronTimings[0] / 1_000_000.0, neuronTimings[1] / 1_000_000.0,
                    neuronTimings[2] / 1_000_000.0, (decoded - inferred) / 1_000_000.0,
                    (decoded - started) / 1_000_000.0));
        }
        if (++inferenceLogCount % 30L == 0L) {
            Log.i(TAG, String.format(Locale.US,
                    "inference returned backend=%s elapsed=%.1fms",
                    backend, (inferred - started) / 1_000_000.0));
        }
        enqueuePidNetMap(depth, depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                frameTimestampSeconds, generation, evidence, crop, started, prepared, inferred, decoded);
        return null;
    }

    /**
     * GPU inference and CPU map fusion use separate bounded stages. A second pair of output
     * buffers makes the handed-off mask immutable until mapping completes. If mapping is still
     * busy, the newer segmentation is discarded instead of accumulating stale map updates.
     */
    private void enqueuePidNetMap(byte[] depth, int depthWidth, int depthHeight,
                                  int depthStride, float depthUnits, Intrinsic intrinsic,
                                  double frameTimestampSeconds, long generation, FrameEvidence evidence, int[] crop,
                                  long started, long prepared, long inferred, long decoded) {
        if (!mapPending.compareAndSet(false, true)) {
            long dropped = droppedMapFrames.incrementAndGet();
            if (dropped == 1L || dropped % 30L == 0L) {
                Log.i(TAG, "semantic map busy; dropped completed inference count=" + dropped);
            }
            return;
        }

        final int[] mapMask;
        final float[] mapConfidence;
        synchronized (pidNetBufferLock) {
            if (recycledMaskBuffer == null || recycledConfidenceBuffer == null) {
                mapPending.set(false);
                throw new IllegalStateException("PIDNet 双缓冲状态无效");
            }
            mapMask = maskBuffer;
            mapConfidence = confidenceBuffer;
            maskBuffer = recycledMaskBuffer;
            confidenceBuffer = recycledConfidenceBuffer;
            recycledMaskBuffer = null;
            recycledConfidenceBuffer = null;
        }

        try {
            mapExecutor.execute(() -> {
                try {
                    Result result = finishInference(
                            mapMask, mapConfidence, OUTPUT_WIDTH, OUTPUT_HEIGHT,
                            depth, depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                            frameTimestampSeconds, generation, evidence, crop, started, prepared, inferred,
                            decoded);
                    if (result != null && generation == vinsGeneration.get() && !closed) {
                        NavigationRecording.safe(() -> com.elabrador.mobilenavigation.archive.NavigationArchive.eventFor(evidence.recordingSessionId,"inference_result_use",NavigationRecording.j("inference_id",evidence.inferenceId,"status","published_to_navigation")));
                        latestResult = result;
                        listener.onResult(result);
                    }
                } catch (Exception error) {
                    if (generation == vinsGeneration.get() && !closed) {
                        listener.onError(errorMessage(error));
                    }
                } finally {
                    synchronized (pidNetBufferLock) {
                        recycledMaskBuffer = mapMask;
                        recycledConfidenceBuffer = mapConfidence;
                    }
                    mapPending.set(false);
                }
            });
        } catch (RejectedExecutionException ignored) {
            synchronized (pidNetBufferLock) {
                recycledMaskBuffer = mapMask;
                recycledConfidenceBuffer = mapConfidence;
            }
            mapPending.set(false);
        }
    }

    private Result finishInference(int[] mask, float[] confidence, int maskWidth,
                                   int maskHeight, byte[] depth, int depthWidth,
                                   int depthHeight, int depthStride, float depthUnits,
                                   Intrinsic intrinsic, double frameTimestampSeconds,
                                   long generation, FrameEvidence evidence, int[] crop, long started, long prepared,
                                   long inferred, long decoded) throws Exception {
        NavigationRecording.safe(() -> NavigationRecording.semantic(mask,confidence,maskWidth,maskHeight,evidence));
        long mapStarted=SystemClock.elapsedRealtimeNanos();
        SemanticPointCloud.Data cloud = SemanticPointCloud.generate(
                mask, confidence, maskWidth, maskHeight, depth,
                depthWidth, depthHeight, depthStride, depthUnits, intrinsic,
                crop[0], crop[1], crop[2], crop[3], MapillaryMetadata.colors(context));
        long cloudBuilt = SystemClock.elapsedRealtimeNanos();
        if (generation != vinsGeneration.get() || closed) return null;
        if (USE_SWINL && cloud.confidence.length == 0) {
            NavigationAudit.log("SEMANTIC_MAP_DROP generation="+generation+" frame="+frameTimestampSeconds
                    +" reason=no_valid_depth");
            return null;
        }
        VinsMono.Pose framePose = vinsPoseHistory.at(frameTimestampSeconds);
        // Faster segmentation may finish before VINS publishes the bracketing pose.
        // Wait only on the map worker; never substitute a later/current pose.
        long poseDeadline = SystemClock.elapsedRealtimeNanos() + TimeUnit.MILLISECONDS.toNanos(250);
        while (framePose == null && !closed && generation == vinsGeneration.get()
                && SystemClock.elapsedRealtimeNanos() < poseDeadline) {
            Thread.sleep(5);
            framePose = vinsPoseHistory.at(frameTimestampSeconds);
        }
        if (framePose == null || closed || generation != vinsGeneration.get()) {
            Log.i(TAG, "semantic map skipped: no matching frame pose t=" + frameTimestampSeconds);
            return null;
        }
        long poseReady = SystemClock.elapsedRealtimeNanos();
        VinsMono.Pose currentPose = vinsPose;
        float[] frameCameraToWorld = framePose == null ? null : framePose.cameraToWorld();
        int[] classColors = MapillaryMetadata.colors(context);
        SourceGroundConfidence.Result sourceGround = USE_SWINL && frameCameraToWorld != null
                ? SourceGroundConfidence.apply(cloud,frameCameraToWorld,new int[]{
                    SemanticPointCloud.sourceTreeColor(classColors[11]),
                    SemanticPointCloud.sourceTreeColor(classColors[15]),
                    SemanticPointCloud.sourceTreeColor(classColors[23])}) : null;
        FrameGroundSemanticFilter.Result frameGround = USE_SWINL || frameCameraToWorld == null
                ? new FrameGroundSemanticFilter.Result(Float.NaN, 0, 0)
                : FrameGroundSemanticFilter.apply(cloud, frameCameraToWorld,
                SemanticPointCloud.sourceTreeColor(
                        classColors[MapillaryMetadata.SIDEWALK_CLASS_INDEX]));
        // The bundled native tree dereferences its root on empty insertion.
        // A frame with no valid depth must leave the tree untouched.
        int inserted = octomapHandle == 0L || framePose == null || cloud.confidence.length == 0
                ? 0 : NativeOctomap.nativeInsert(
                octomapHandle, cloud.xyz, cloud.semanticRgb, cloud.confidence,
                frameCameraToWorld);
        VinsMono.Pose recordedCapturePose = framePose;
        NavigationRecording.safe(() -> NavigationRecording.cloud(cloud,recordedCapturePose,evidence));
        long mapInserted = SystemClock.elapsedRealtimeNanos();
        if(sourceGround!=null) NavigationAudit.log("SOURCE_GROUND_AUDIT generation="+generation
                +" frame="+frameTimestampSeconds+" plane_valid="+sourceGround.planeValid
                +" candidates="+sourceGround.candidatePoints+" inliers="+sourceGround.inliers
                +" boosted="+sourceGround.boostedPoints);
        if (generation != vinsGeneration.get() || closed) return null;
        if (USE_SWINL && inserted <= 0) {
            NavigationAudit.log("SEMANTIC_MAP_DROP generation="+generation+" frame="+frameTimestampSeconds
                    +" reason=no_inserted_points");
            return null;
        }
        int leafCount = octomapHandle == 0L ? 0 : NativeOctomap.nativeLeafCount(octomapHandle);
        int gridKnown = 0;
        int measuredCells = 0;
        float observedForwardMeters = Float.NaN;
        float groundHeight = Float.NaN;
        int groundClearedCells = 0;
        int groundSupportCells = 0;
        int groundPositiveCostCells = 0;
        int groundCandidateCells = 0;
        int mapHeldCells = 0;
        int[] localCostGrid = null;
        int[] displayCostGrid = null;
        float[] publishedLeaves=null;
        LocalMapStabilizer.Snapshot publishedStable=null;
        VinsMono.Pose projectionPose=framePose;
        if (octomapHandle != 0L && leafCount > 0) {
            float[] leaves = NativeOctomap.nativeExportLeafs(octomapHandle);
            // Fusion and height/cost remain anchored to acquisition. Only the
            // final world-to-screen adapter follows the latest measured pose.
            if(USE_SWINL) {
                VinsMono.Pose measuredPose=vinsPose;
                long poseAge=measuredPose==null?Long.MAX_VALUE:
                        (long)(System.currentTimeMillis()-measuredPose.timestamp*1000);
                projectionPose=SourceProjectionPose.select(framePose,measuredPose,poseAge,
                        generation==vinsGeneration.get() && !closed);
                NavigationAudit.log("SOURCE_PROJECTION_AUDIT generation="+generation
                        +" frame="+frameTimestampSeconds+" capture_pose_t="+framePose.timestamp
                        +" projection_pose_t="+projectionPose.timestamp+" projection_pose_age_ms="+poseAge
                        +" projection_fallback="+(projectionPose==framePose)
                        +" projection_yaw_delta="+Math.toDegrees(normalizeRadians(
                                projectionPose.egoRightAxisYawRadians()-framePose.egoRightAxisYawRadians()))
                        +" projection_xy_delta="+Math.hypot(projectionPose.x-framePose.x,projectionPose.y-framePose.y));
            }
            float locationX = projectionPose == null ? 0f : (float) projectionPose.x;
            float locationY = projectionPose == null ? 0f : (float) projectionPose.y;
            float locationZ = projectionPose == null ? 0f : (float) projectionPose.z;
            float yaw = projectionPose == null ? 0f : projectionPose.egoRightAxisYawRadians();
            MapTransform.Grid grid = USE_SWINL
                    ? MapTransform.octree2localprmapSource(context,leaves,
                        (float)framePose.x,(float)framePose.y,(float)framePose.z,locationX,locationY,yaw,
                        false, NavigationRecording.active(evidence.recordingSegment))
                    : MapTransform.octree2localprmapHeightEgo(context,leaves,locationX,locationY,locationZ,yaw,USE_PIDNET);
            gridKnown = grid.known;
            if (grid.diagnosticCells != null) {
                JSONObject metadata = NavigationRecording.evidence(evidence);
                NavigationRecording.put(metadata, "capture_pose", NavigationRecording.pose(framePose));
                NavigationRecording.put(metadata, "map_pose", NavigationRecording.pose(projectionPose));
                NavigationRecording.gridStages(grid, evidence, metadata);
            }
            measuredCells = grid.measuredCells;
            observedForwardMeters = grid.observedForwardMeters;
            displayCostGrid=grid.displayCost;
            groundHeight = grid.groundHeight;
            groundClearedCells = grid.groundClearedCells;
            groundSupportCells = grid.groundSupportCells;
            groundPositiveCostCells = grid.groundPositiveCostCells;
            groundCandidateCells = grid.groundCandidateCells;
            long observedAt = System.nanoTime();
            LocalMapStabilizer.Snapshot stable = USE_SWINL
                    ? new LocalMapStabilizer.Snapshot(grid.cost,projectionPose,observedAt,frameTimestampSeconds)
                    : localMapStabilizer.update(grid.cost, projectionPose, observedAt, frameTimestampSeconds);
            localCostGrid = stable.costs;
            for (int i = 0; i < localCostGrid.length; i++) {
                if (localCostGrid[i] != grid.cost[i]) mapHeldCells++;
            }
            if (generation != vinsGeneration.get() || closed) return null;
            // Publish leaves and their filtered costs together. Pose-only refreshes
            // must not bypass the filter or count the same observation again.
            publishedLeaves=leaves;
            publishedStable=stable;
            localMapStampNanos = observedAt;
        }
        long gridBuilt = SystemClock.elapsedRealtimeNanos();
        if (mapRateStarted == 0L) mapRateStarted = gridBuilt;
        else if (++mapRateCount == 30L) {
            Log.i(TAG, String.format(Locale.US,
                    "MAP_THROUGHPUT fps=%.3f valid_updates=%d frame_age_ms=%.1f pose_wait_ms=%.1f",
                    mapRateCount * 1e9 / (gridBuilt - mapRateStarted), mapRateCount,
                    System.currentTimeMillis() - frameTimestampSeconds * 1000.0,
                    (poseReady - cloudBuilt) / 1e6));
            mapRateStarted = gridBuilt;
            mapRateCount = 0;
        }
        double poseDelta = framePose == null || currentPose == null ? Double.NaN
                : Math.sqrt(Math.pow(currentPose.x - framePose.x, 2)
                + Math.pow(currentPose.y - framePose.y, 2)
                + Math.pow(currentPose.z - framePose.z, 2));
        double yawDelta = framePose == null || currentPose == null ? Double.NaN
                : Math.toDegrees(normalizeRadians(currentPose.egoRightAxisYawRadians()
                - framePose.egoRightAxisYawRadians()));
        if (++mapStageLogCount % 30L == 0L) {
            Log.i(TAG, String.format(Locale.US,
                    "stages total=%dms prep=%d model=%d decode=%d cloud=%d octomap=%d grid=%d pose_wait=%d "
                            + "frame_pose_delta=%.3fm yaw_delta=%.2fdeg points=%d leaves=%d known=%d "
                            + "frame_ground=%.3fm/%d/%d ground=%.3fm support=%d positive=%d candidates=%d cleared=%d map_held=%d",
                    millis(gridBuilt - started), millis(prepared - started),
                    millis(inferred - prepared), millis(decoded - inferred),
                    millis(cloudBuilt - decoded), millis(mapInserted - poseReady),
                    millis(gridBuilt - mapInserted), millis(poseReady - cloudBuilt), poseDelta, yawDelta,
                    inserted, leafCount, gridKnown, frameGround.groundHeight,
                    frameGround.supportCells, frameGround.correctedPoints, groundHeight,
                    groundSupportCells, groundPositiveCostCells, groundCandidateCells,
                    groundClearedCells, mapHeldCells));
        }
        Result result = summarize(mask, maskWidth, maskHeight, inserted, leafCount, gridKnown,
                localCostGrid, groundHeight, groundClearedCells, millis(inferred - prepared))
                .withMapPose(projectionPose).withEvidence(evidence)
                .withDisplayCostGrid(displayCostGrid);
        if(publishedLeaves!=null && generation==vinsGeneration.get() && !closed)
            latestOctomap=new OctomapSnapshot(publishedLeaves,publishedStable,result);
        if(publishedLeaves!=null) {
            float[] recordedLeaves=publishedLeaves;
            NavigationRecording.safe(() -> NavigationRecording.map(recordedLeaves,result,recordedCapturePose));
            NavigationRecording.safe(() -> FullMapRecorder.record(octomapHandle,evidence));
        }
        if(USE_SWINL) latestInference=new InferenceTiming(evidence,prepared-started,inferred-prepared,
                decoded-inferred,gridBuilt-decoded);
        NavigationAudit.log("MAP_QUEUE_AUDIT frame="+frameTimestampSeconds
                +" map_queue_ms="+millis(mapStarted-decoded));
        NavigationAudit.log(String.format(Locale.US,
                "FRAME_AUDIT generation=%d frame=%.6f pose=%.6f age_ms=%d queue_ms=%d model_ms=%d map_ms=%d "
                        +"prep_ms=%d decode_ms=%d cloud_ms=%d pose_wait_ms=%d insert_ms=%d grid_ms=%d class=%s known=%d measured=%d observed_forward_m=%.2f",
                generation,frameTimestampSeconds,framePose.timestamp,evidence.ageMillis(SystemClock.elapsedRealtime()),
                millis(started)-evidence.submittedElapsedMillis,millis(inferred-prepared),millis(gridBuilt-decoded),
                  millis(prepared-started),millis(decoded-inferred),millis(cloudBuilt-mapStarted),millis(poseReady-cloudBuilt),
                millis(mapInserted-poseReady),millis(gridBuilt-mapInserted),result.label,result.costGridKnownCount,
                measuredCells,observedForwardMeters));
        return result;
    }

    private static long millis(long nanos) {
        return TimeUnit.NANOSECONDS.toMillis(nanos);
    }

    private static double normalizeRadians(double radians) {
        while (radians > Math.PI) radians -= Math.PI * 2.0;
        while (radians < -Math.PI) radians += Math.PI * 2.0;
        return radians;
    }

    /** Reprojects the latest immutable OctoMap snapshot around the current VINS pose. */
    Result reprojectLatestLocalMap() throws Exception {
        OctomapSnapshot snapshot = latestOctomap;
        Result base = snapshot==null ? null : snapshot.result;
        float[] leaves = snapshot == null ? null : snapshot.leaves;
        VinsMono.Pose pose = vinsPose;
        long now = System.nanoTime();
        if (base == null || base.evidence==null || !base.evidence.fresh(SystemClock.elapsedRealtime())
                || leaves == null || leaves.length == 0 || pose == null
                || now - localMapStampNanos > MAP_LIFE_NANOS
                || now - vinsPoseStampNanos > POSE_LIFE_NANOS) {
            return null;
        }
        // Reprojection follows the current measured pose; the immutable cost snapshot
        // remains the sole temporal filter and does not hide motion.
        VinsMono.Pose projectionPose = pose;
        MapTransform.Grid grid = MapTransform.octree2localprmapHeightEgo(
                context, leaves, (float) projectionPose.x, (float) projectionPose.y, (float) projectionPose.z,
                projectionPose.egoRightAxisYawRadians(), USE_PIDNET);
        int[] stableCosts = snapshot.stable.reproject(grid.cost, pose, now);
        return new Result(base.isNotWalkable, base.label, base.areaRatio,
                base.inferenceMillis, base.backend, base.leftCost, base.centerCost,
                base.rightCost, base.obstacleDistance, base.semanticPointCount,
                base.octomapLeafCount, grid.known, grid.groundHeight,
                grid.groundClearedCells, stableCosts, projectionPose).withEvidence(base.evidence);
    }


    String localMapWaitingReason() {
        long now = System.nanoTime();
        if (vinsPose == null) return "等待 VINS 位姿";
        if (vinsPoseStampNanos == 0L || now - vinsPoseStampNanos > POSE_LIFE_NANOS) {
            return "VINS 位姿已超过 1.5 秒未更新";
        }
        OctomapSnapshot snapshot = latestOctomap;
        if (snapshot == null || snapshot.leaves.length == 0) {
            return "等待语义点云/OctoMap局部代价图";
        }
        if (localMapStampNanos == 0L || now - localMapStampNanos > MAP_LIFE_NANOS) {
            return "语义局部地图已超过 1.5 秒未更新";
        }
        return "等待局部地图刷新";
    }

    private Result summarize(int[] mask, int maskWidth, int maskHeight, int pointCount,
                             int leafCount, int gridKnown, int[] localCostGrid,
                             float groundHeight, int groundClearedCells,
                             long inferenceMillis) {
        // Navigation costs come from the native semantic cloud, OctoMap and
        // the source map_transform implementation passed in localCostGrid.
        int centerPixel = (maskHeight / 2) * maskWidth + maskWidth / 2;
        int classId = mask[centerPixel];
        return new Result(false, LABELS[classId], 0f, inferenceMillis, backend,
                Float.NaN, Float.NaN, Float.NaN, Float.NaN, pointCount, leafCount, gridKnown,
                groundHeight, groundClearedCells, localCostGrid);
    }

    private OrtSession.SessionOptions xnnpackOptions() throws Exception {
        OrtSession.SessionOptions options = new OrtSession.SessionOptions();
        options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT);
        options.setIntraOpNumThreads(INFERENCE_THREADS);
        options.setInterOpNumThreads(1);
        options.addConfigEntry("session.intra_op.allow_spinning", "0");
        options.addConfigEntry("session.inter_op.allow_spinning", "0");
        options.addXnnpack(Collections.singletonMap(
                "intra_op_num_threads", Integer.toString(INFERENCE_THREADS)));
        return options;
    }

    private OrtSession.SessionOptions webGpuOptions() throws Exception {
        OrtSession.SessionOptions options = new OrtSession.SessionOptions();
        options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT);
        options.setIntraOpNumThreads(1);
        options.setInterOpNumThreads(1);
        options.addConfigEntry("session.intra_op.allow_spinning", "0");
        options.addConfigEntry("session.inter_op.allow_spinning", "0");
        options.addWebGPU(Collections.emptyMap());
        return options;
    }

    private OrtSession.SessionOptions cpuOptions() throws Exception {
        OrtSession.SessionOptions options = new OrtSession.SessionOptions();
        options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT);
        options.setIntraOpNumThreads(INFERENCE_THREADS);
        options.setInterOpNumThreads(1);
        options.addConfigEntry("session.intra_op.allow_spinning", "0");
        options.addConfigEntry("session.inter_op.allow_spinning", "0");
        return options;
    }

    private File prepareModelFile() throws Exception {
        File directory = new File(context.getFilesDir(), "models");
        if (!directory.exists() && !directory.mkdirs()) {
            throw new IllegalStateException("无法创建模型目录");
        }
        String assetName = new File(MODEL_ASSET).getName();
        File model = new File(directory, assetName);
        if (model.isFile() && model.length() == MODEL_BYTES) {
            deleteObsoleteModel(directory, assetName);
            return model;
        }

        File temporary = new File(directory, model.getName() + ".tmp");
        try (InputStream input = context.getAssets().open(MODEL_ASSET);
             FileOutputStream output = new FileOutputStream(temporary)) {
            byte[] buffer = new byte[1024 * 1024];
            int count;
            while ((count = input.read(buffer)) >= 0) {
                output.write(buffer, 0, count);
            }
        }
        if (temporary.length() != MODEL_BYTES) {
            throw new IllegalStateException("模型复制不完整：" + temporary.length());
        }
        if (model.exists() && !model.delete()) {
            throw new IllegalStateException("无法替换旧模型");
        }
        if (!temporary.renameTo(model)) {
            throw new IllegalStateException("无法启用已复制模型");
        }
        deleteObsoleteModel(directory, assetName);
        return model;
    }

    private void deleteObsoleteModel(File directory, String currentName) {
        String[] obsoleteNames = {
                "mask2former-R50-mapillary-semantic-320.onnx",
                "mask2former-swinL-semantic.onnx",
                "mask2former-swinL-mapillary-semantic-480.onnx",
                "mask2former-swinL-mapillary-semantic-640x480.onnx",
                "pidnet-s-cityscapes-1024.tflite",
                "swinl-npu-fast-20261103-v4.plan"
        };
        for (String name : obsoleteNames) {
            if (name.equals(currentName)) continue;
            File obsolete = new File(directory, name);
            if (obsolete.isFile()) {
                // Best-effort cleanup after the source model is known to be valid.
                obsolete.delete();
            }
        }
    }

    static int[] modelAspectCrop(int sourceWidth, int sourceHeight,
                                 int modelWidth, int modelHeight) {
        if (sourceWidth <= 0 || sourceHeight <= 0 || modelWidth <= 0 || modelHeight <= 0) {
            throw new IllegalArgumentException("image dimensions must be positive");
        }
        int cropWidth = sourceWidth;
        int cropHeight = sourceHeight;
        long sourceCross = (long) sourceWidth * modelHeight;
        long modelCross = (long) sourceHeight * modelWidth;
        if (sourceCross > modelCross) {
            cropWidth = Math.max(1, sourceHeight * modelWidth / modelHeight);
        } else if (sourceCross < modelCross) {
            cropHeight = Math.max(1, sourceWidth * modelHeight / modelWidth);
        }
        return new int[]{
                (sourceWidth - cropWidth) / 2,
                (sourceHeight - cropHeight) / 2,
                cropWidth,
                cropHeight
        };
    }

    private String errorMessage(Exception error) {
        String message = error.getMessage();
        return message == null ? error.getClass().getSimpleName() : message;
    }

    @Override
    public synchronized void close() {
        if (closed) return;
        closed = true;
        NavigationRecording.safe(() -> com.elabrador.mobilenavigation.archive.NavigationArchive.event("vins_map_reset", NavigationRecording.j("previous_generation",vinsGeneration.get())));
        vinsGeneration.incrementAndGet();
        vinsPoseHistory.clear();
        executor.execute(this::closeInferenceResources);
        executor.shutdown();
        phoneGeometry.shutdown();
        mapExecutor.execute(this::closeMapResources);
        mapExecutor.shutdown();
    }

    private void closeMapResources() {
        pendingPhoneCloud = null;
        if (glassesMap != null) {
            glassesMap.close();
            glassesMap = null;
        }
        long map = octomapHandle;
        octomapHandle = 0L;
        if (map != 0L) {
            NativeOctomap.nativeDestroy(map);
        }
    }

    private void closeInferenceResources() {
        OrtSession current = session;
        session = null;
        if (current != null) {
            try {
                current.close();
            } catch (Exception ignored) {
                // The process is shutting down.
            }
        }
        Interpreter interpreter = liteRtInterpreter;
        liteRtInterpreter = null;
        if (interpreter != null) interpreter.close();
        GpuDelegate gpuDelegate = liteRtGpuDelegate;
        liteRtGpuDelegate = null;
        if (gpuDelegate != null) gpuDelegate.close();
        closeSwinl();
        long currentNeuronHandle = neuronHandle;
        neuronHandle = 0L;
        if (currentNeuronHandle != 0L) NativeNeuronShim.nativeDestroy(currentNeuronHandle);
    }

    private void closeSwinl() {
        SwinlNpuEngine current = swinlEngine;
        swinlEngine = null;
        if (current != null) current.close();
    }
}
