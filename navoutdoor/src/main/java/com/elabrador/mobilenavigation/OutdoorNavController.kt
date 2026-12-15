package com.elabrador.mobilenavigation

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.hardware.GeomagneticField
import android.location.Location
import android.location.LocationManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.core.content.ContextCompat
import com.intel.realsense.librealsense.Align
import com.intel.realsense.librealsense.CameraInfo
import com.intel.realsense.librealsense.Config
import com.intel.realsense.librealsense.DepthFrame
import com.intel.realsense.librealsense.Device
import com.intel.realsense.librealsense.DeviceList
import com.intel.realsense.librealsense.DeviceListener
import com.intel.realsense.librealsense.Extension
import com.intel.realsense.librealsense.Extrinsic
import com.intel.realsense.librealsense.Frame
import com.intel.realsense.librealsense.FrameCallback
import com.intel.realsense.librealsense.FrameMetadata
import com.intel.realsense.librealsense.FrameSet
import com.intel.realsense.librealsense.Intrinsic
import com.intel.realsense.librealsense.MotionFrame
import com.intel.realsense.librealsense.Option
import com.intel.realsense.librealsense.Pipeline
import com.intel.realsense.librealsense.PipelineProfile
import com.intel.realsense.librealsense.RsContext
import com.intel.realsense.librealsense.Sensor
import com.intel.realsense.librealsense.StreamFormat
import com.intel.realsense.librealsense.StreamProfile
import com.intel.realsense.librealsense.StreamType
import com.intel.realsense.librealsense.TimestampDomain
import com.intel.realsense.librealsense.VideoFrame
import com.intel.realsense.librealsense.VideoStreamProfile
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.nio.charset.StandardCharsets
import java.util.ArrayDeque
import java.util.Arrays
import java.util.Locale
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * Severity/color classification that replaces the original app's `R.color.nav_*` resource
 * lookups, since `:navoutdoor` ships no `res/` directory of its own (see deviation notes in the
 * final report). Callback consumers (e.g. `NavigateFragment`) decide the actual color.
 */
enum class GuidanceLevel { SAFE, WARNING, DANGER, MUTED }

enum class PhoneSemanticState { LOADING, WARMING, RETRYING, READY, FAILED }

/** Mirrors [LocalPlanner.PathResult]'s fields for cross-package delivery via [OutdoorNavController.Listener]. */
data class LocalPlanSnapshot(
    val worldPath: List<FloatArray>,
    val planned: Boolean,
    val success: Boolean,
    val steeringDegrees: Float,
    val blocked: Boolean,
    val startCost: Int,
    val targetCost: Int,
    val obstacleCount: Int,
    val visualizationGrid: Array<IntArray>?,
    val waitingReason: String?,
    val cameraSeconds: Double? = null,
    val captureElapsedMillis: Long = -1L,
    val frameGeneration: Long = -1L
)

/** Mirrors [AmapRouteClient.PlaceSuggestion]'s fields for cross-package delivery. */
data class PlaceSuggestion(
    val name: String,
    val address: String,
    val latitude: Double,
    val longitude: Double,
    val distanceMeters: Int
)

data class VisionHintSettings(
    val enabled: Boolean,
    val key: String,
    val endpoint: String,
    val model: String
)

/**
 * Plain-Kotlin, non-Activity port of `mobile-navigation`'s `MainActivity`: RealSense depth/VINS
 * streaming, VINS-Mono visual-inertial fusion, semantic segmentation, A* local planning, AMap
 * routing/navigation guidance and dynamic heading calibration. All UI is expressed through
 * [Listener] callbacks instead of direct view mutation; the host (e.g. `NavigateFragment`) is
 * responsible for rendering and for the actual `requestPermissions` calls.
 *
 * See the accompanying report for a full list of intentional deviations from `MainActivity`.
 */
class OutdoorNavController(
    private val context: Context,
    private val amapWebKey: String,
    private val listener: Listener
) {

    interface Listener {
        fun onCameraStatus(text: String)
        fun onGuidanceChanged(text: String, level: GuidanceLevel)
        fun onDistances(left: String, center: String, right: String)
        fun onSemanticOverlay(text: String, level: GuidanceLevel)
        fun onLocalPlan(plan: LocalPlanSnapshot)
        /** A* single-run timing/refresh diagnostics, kept separate from [onSemanticOverlay] so the
         * two don't overwrite each other with different line counts on the same view. */
        fun onLocalPlanMetrics(text: String, level: GuidanceLevel)
        fun onHeading(headingDegrees: Float, text: String)
        fun onLocation(location: Location, text: String)
        fun onLocationStatus(text: String)
        fun onSuggestions(suggestions: List<PlaceSuggestion>)
        fun onRouteStatus(text: String)
        fun onNavigationStatus(text: String, visible: Boolean)
        fun onFrameStatus(text: String)
        fun onCalibrationStatus(text: String, calibrated: Boolean, recalibrationRequired: Boolean)
        fun onNavigationStarted()
        /** Stable failure callback for archive ownership; does not change routing behavior. */
        fun onNavigationStartFailed(reason: String) {}
        fun onNavigationEnded()
        fun onArrived()
        /** Justified addition (not in the directive's literal list): the depth preview bitmap MainActivity rendered into `depthPreview`. */
        fun onDepthPreview(bitmap: Bitmap?)
        /** Reuses the existing RGB8 stream and is available before VINS initialization. */
        fun onColorPreview(bitmap: Bitmap?)
        /** Justified addition: the VINS status panel MainActivity rendered into `vinsStatusPanel`. */
        fun onVinsStatus(text: String, level: GuidanceLevel)
        fun onVisionHints(primary: String, diagnostic: String, enabled: Boolean)
    }

    companion object {
        private const val TAG = "MobileNavigation"
        private const val VALID_MIN_METERS = 0.25f
        private const val VALID_MAX_METERS = 6.0f
        private const val OBSTACLE_METERS = 1.2f
        private const val STOP_METERS = 0.65f
        private const val SAMPLE_STEP_PIXELS = 12
        private const val PREVIEW_DOWNSAMPLE = 2
        private const val VIDEO_WIDTH = 640
        private const val VIDEO_HEIGHT = 480
        private const val VIDEO_FPS = 30
        private const val NAVIGATION_FRAME_INTERVAL = 3
        private const val PREVIEW_FRAME_INTERVAL = 6
        private const val PREVIEW_MAX_METERS = 4.0f
        private const val COLOR_WIDTH = VIDEO_WIDTH
        private const val COLOR_HEIGHT = VIDEO_HEIGHT
        private val COLOR_FRAME_INTERVAL = BuildConfig.SEMANTIC_FRAME_INTERVAL
        private val SOURCE_SWINL = BuildConfig.SEMANTIC_MODEL_KIND == "SWINL_NPU"
        private const val COLOR_AUTO_EXPOSURE_LIMIT_US = 16_000f
        private const val COLOR_METADATA_LOG_INTERVAL = 30
        // One second of source frames prevents UI/GC pauses from becoming VINS image
        // timestamp discontinuities. The upstream ROS subscribers use deeper queues.
        private const val VIDEO_FRAME_QUEUE_CAPACITY = VIDEO_FPS + 2
        private val DEPTH_PALETTE = createDepthPalette()
        private const val PREFS_NAME = "outdoor_nav_prefs"
        private const val VISION_PREFS_NAME = "qwen_visual_hints"
        private const val VISION_ENABLED = "enabled"
        private const val VISION_KEY = "key"
        private const val VISION_ENDPOINT = "endpoint"
        private const val VISION_MODEL = "model"
        private const val DEFAULT_VISION_MODEL = "qwen3-vl-plus"
        private const val DEFAULT_VISION_ENDPOINT =
            "https://llm-kxnt0v5zfjcvnwzv.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
        private const val AUTOMATIC_REROUTE_MIN_INTERVAL_MS = 15_000L

        private fun createDepthPalette(): IntArray {
            val palette = IntArray(256)
            for (i in palette.indices) {
                val hue = i * 240f / 255f
                palette[i] = Color.HSVToColor(floatArrayOf(hue, 1f, 1f))
            }
            return palette
        }

        private fun newVinsExecutor(name: String): ExecutorService =
            Executors.newSingleThreadExecutor { runnable ->
                Thread({
                    Process.setThreadPriority(Process.THREAD_PRIORITY_MORE_FAVORABLE)
                    runnable.run()
                }, name)
            }
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private fun runOnUiThread(action: () -> Unit) {
        if (released) return
        mainHandler.post { if (!released) action() }
    }

    @Volatile private var released = false

    private val streaming = AtomicBoolean(false)
    private val diagnosticRgbWritten = AtomicBoolean(false)
    private val diagnosticRgbFrames = AtomicLong()
    private val previewUpdatePending = AtomicBoolean(false)
    private val colorPreviewPending = AtomicBoolean(false)
    @Volatile private var colorPreviewGeneration = 0L
    private val imuWatchdog = D455ImuWatchdog()
    private val uiUpdatePending = AtomicBoolean(false)
    private var previewDepthBuffer: ByteArray? = null
    private var previewAlternateDepthBuffer: ByteArray? = null
    private var previewPixelBuffer: IntArray? = null
    private var lastRecordedCalibration = ""
    private var previewBitmap: Bitmap? = null
    @Volatile private var previewValidPercent = Float.NaN
    @Volatile private var previewUsesNativeDepth = false

    @Volatile private var depthCameraEnabled = false
    private val glassesGuidance = GlassesNavigationGuidance(STOP_METERS, OBSTACLE_METERS)
    private var glassesObstaclePreviewEnabled = false
    private var glassesGeneration = 0L
    // A new walking route changes the target, not the camera stream or its VINS clock.
    private var glassesRouteRevision = 0L
    private var glassesRouteBearing = Float.NaN
    private var glassesRouteBearingAt = -1L
    private var lastGlassesSpeech = ""
    private var showingGlassesHeldMap = false
    private var glassesPoseGeneration: Long? = null
    private var glassesHeadingAlignmentRequired = false
    private var glassesHeadingReference: GlassesSemanticMap.HeadingReference? = null
    @Volatile private var depthCameraGeneration = 0L
    private var rsContext: RsContext? = null
    private var streamingThread: Thread? = null
    @Volatile private var activityResumed = false
    private var restartStreamingWhenStopped = false

    private var phonePoseTracker: PhonePoseTracker? = null
    private var amapRouteClient: AmapRouteClient? = AmapRouteClient(context.applicationContext)
    private var semanticSegmenter: SemanticSegmenter? = null

    private val localPlanner = LocalPlanner(SOURCE_SWINL)
    private val vinsInput = VinsInputBuffer()
    private val vinsTimestampMapper = RealSenseTimestampMapper()
    private val calibrationVinsPoseHistory = VinsPoseHistory()
    @Volatile private var latestPoseCaptureMillis = -1L
    @Volatile private var vinsMono: VinsMono? = null
    @Volatile private var latestVinsPose: VinsMono.Pose? = null
    @Volatile private var latestLocalPlan: LocalPlanner.PathResult = LocalPlanner.PathResult.waitingForTarget()
    private val routeFollower = RouteFollower()
    private val dynamicHeadingCalibrator = DynamicHeadingCalibrator()
    /** A real VINS frame restart invalidates the heading transform.  Do not
     * silently auto-align a new frame before the user has physically aligned
     * the phone top with the D455F and confirmed it. */
    @Volatile private var manualRecalibrationRequired = false
    private var currentRoute: AmapRouteClient.RouteResult? = null
    @Volatile private var navigationActive = false
    /** 附近地点搜索可使用较新的网络粗定位。 */
    @Volatile private var destinationSearchLocation: Location? = null
    @Volatile private var lastLocation: Location? = null
    @Volatile private var currentHeading = Float.NaN
    @Volatile private var latestHeadingNanos = 0L
    private val declinationPosition = DeclinationPosition()

    private val searchHandler = Handler(Looper.getMainLooper())
    private val localPlanHandler = Handler(Looper.getMainLooper())
    private val vinsExecutor = newVinsExecutor("vins-feature-tracker")
    private val vinsEstimatorExecutor = newVinsExecutor("vins-estimator")
    private val vinsDrainPending = AtomicBoolean(false)

    // Match the source estimator_node FIFO: every feature message must be paired
    // with the IMU interval ending at that image timestamp, in timestamp order.
    private val vinsEstimateQueueLock = Object()
    private val pendingVinsEstimates = ArrayDeque<VinsEstimateWork>()
    private val vinsEstimatePending = AtomicBoolean(false)

    private val localPlanExecutor = Executors.newSingleThreadExecutor()
    private val localPlanPending = AtomicBoolean(false)
    private val localPlanRefreshRequested = AtomicBoolean(false)
    private val pendingLocalPlanMap = AtomicReference<SemanticSegmenter.Result?>()
    private val localPlanSequence = AtomicLong()
    private val localPlanGeneration = AtomicLong()
    @Volatile private var latestRenderedLocalPlanSequence = 0L
    @Volatile private var latestSemanticResultNanos = 0L
    @Volatile private var latestLocalPlanDurationNanos = -1L
    @Volatile private var latestLocalPlanRefreshNanos = -1L
    @Volatile private var latestLocalPlanCompletedNanos = 0L
    @Volatile private var latestLocalPlanInputAgeNanos = -1L
    @Volatile private var hasValidLocalPlanDisplay = false
    @Volatile private var latestPlanEvidence: FrameEvidence? = null
    @Volatile private var planObservation = PlanObservation(
        LocalPlanner.PathResult.waitingForTarget(), null)
    private var cueEvidence: FrameEvidence? = null
    private var lastAuditCue = ""
    private var lastAuditReason = ""
    private var lastAuditNanos = 0L
    private var lastCalibrationPanelMillis = 0L
    private val renderedObservations = ObservationRefreshTracker()

    @Volatile private var vinsInitialized = false
    @Volatile private var vinsResetCount = 0
    private var consecutiveUninitializedPoses = 0
    @Volatile private var latestVinsPoseNanos = 0L

    private val guidanceStabilizer = GuidanceStabilizer()
    private val guidanceTextComposer = GuidanceTextComposer()
    // Advance cue state once per immutable planning result, not per UI redraw.
    private var lastCuePlan: LocalPlanner.PathResult? = null
    private var lastPlanCue = ""
    private val navigationCueTracker = NavigationCue.Tracker()
    private var destinationGeneration = 0L
    private var pendingDestinationSearch: Runnable? = null
    private var selectedDestination: AmapRouteClient.PlaceSuggestion? = null
    private var automaticRerouteInFlight = false
    private var lastAutomaticRerouteRequestMillis = -AUTOMATIC_REROUTE_MIN_INTERVAL_MS
    /** 定位到达前发起的附近地点搜索请求的关键字：定位权限刚授予时手机定位尚未就位，
     * 记下关键字待 [onLocation] 首次收到定位后自动补搜一次，避免用户必须重启应用。 */
    private var pendingLocationSearchKeyword: String? = null
    @Volatile private var latestSemanticResult: SemanticSegmenter.Result = SemanticSegmenter.Result.waiting()
    private var navigationWakeLock: PowerManager.WakeLock? = null

    private data class PlanObservation(
        val plan: LocalPlanner.PathResult,
        val evidence: FrameEvidence?
    )

    private val visionPreferences =
        context.getSharedPreferences(VISION_PREFS_NAME, Context.MODE_PRIVATE)
    @Volatile private var visionHintSnapshot = VisionHintSnapshot.EMPTY
    private val visionHints = QwenVisionHints(context.applicationContext) { primary, diagnostic, snapshot ->
        visionHintSnapshot = snapshot
        listener.onVisionHints(primary, diagnostic, visionHintSettings().enabled)
        renderDirectionGuidance()
    }
    private val safetyTick = object : Runnable {
        override fun run() {
            if (released) return
            tryAutoAlignedCalibration()
            if (navigationActive && depthCameraEnabled) renderLocalPlanMetrics()
            renderDirectionGuidance()
            val now = SystemClock.elapsedRealtime()
            // 不再因地图观测过期而清空/替换已显示的局部地图——保留最后一次成功渲染的旧地图，
            // 不弹出"观测已过期，等待新地图"提示。语音安全停止判定（renderDirectionGuidance
            // 中的 observationFresh）不受影响，数据过期时仍会正确提示"停止"/"等待"。
            if (now - lastCalibrationPanelMillis >= 1000L) {
                lastCalibrationPanelMillis = now
                renderDynamicHeadingCalibration()
            }
            if (navigationActive) updateNavigationGuidance()
            mainHandler.postDelayed(this, 100L)
        }
    }

    init {
        NavigationRecording.initialize(context.applicationContext)
        RuntimeRecordingConfiguration.observe("navigation", NavigationRecording.j(
            "available", true, "source", "OutdoorNavController runtime constants",
            "depth_valid_min_m", VALID_MIN_METERS, "depth_valid_max_m", VALID_MAX_METERS,
            "obstacle_warning_m", OBSTACLE_METERS, "stop_distance_m", STOP_METERS,
            "phone_depth_stop_release_distance_m", STOP_METERS + GlassesNavigationGuidance.PHONE_STOP_RELEASE_MARGIN_METERS,
            "phone_depth_stop_max_age_ms", GlassesObstacleGuidance.MAX_AGE_MILLIS,
            "depth_sample_step_pixels", SAMPLE_STEP_PIXELS,
            "camera_requested_width", VIDEO_WIDTH, "camera_requested_height", VIDEO_HEIGHT,
            "camera_requested_fps", VIDEO_FPS, "gyro_requested_hz", 200, "accel_requested_hz", 100,
            "navigation_frame_interval", NAVIGATION_FRAME_INTERVAL,
            "preview_frame_interval", PREVIEW_FRAME_INTERVAL,
            "semantic_frame_interval", COLOR_FRAME_INTERVAL,
            "video_input_queue_capacity", VIDEO_FRAME_QUEUE_CAPACITY,
            "color_auto_exposure_limit_us", COLOR_AUTO_EXPOSURE_LIMIT_US,
            "automatic_reroute_min_interval_ms", AUTOMATIC_REROUTE_MIN_INTERVAL_MS,
            "route_provider", "AMap walking", "route_coordinate_system", "GCJ02"))
        NavigationAudit.start(context.applicationContext)
        val settings = visionHintSettings()
        visionHints.configure(settings.key, settings.endpoint, settings.model, settings.enabled)
        dynamicHeadingCalibrator.startAutoAligned()
        mainHandler.postDelayed(safetyTick, 100L)

        val power = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
        if (power != null) {
            navigationWakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "$TAG:navigation")
            navigationWakeLock?.setReferenceCounted(false)
        }

        semanticSegmenter = SemanticSegmenter(context.applicationContext, object : SemanticSegmenter.Listener {
            override fun onInference(timing: InferenceTiming) {
                NavigationRecording.safe {
                    if (NavigationRecording.accepts(timing.evidence)) {
                        com.elabrador.mobilenavigation.archive.NavigationArchive.eventFor(timing.evidence.recordingSessionId, "inference_timing", NavigationRecording.j(
                            "evidence", NavigationRecording.evidence(timing.evidence), "prep_ns", timing.prepNanos,
                            "model_ns", timing.modelNanos, "decode_ns", timing.decodeNanos, "map_ns", timing.mapNanos))
                    }
                }
                runOnUiThread { renderLocalPlanMetrics() }
            }
            override fun onStatus(status: String) {
                runOnUiThread {
                    listener.onSemanticOverlay(status, GuidanceLevel.MUTED)
                    if (SOURCE_SWINL && navigationActive && !hasValidLocalPlanDisplay &&
                        routeFollower.hasRoute()) {
                        listener.onLocalPlan(waitingForFirstMap().toSnapshot())
                    }
                }
            }

            override fun onResult(result: SemanticSegmenter.Result) {
                if (!depthCameraEnabled) return
                latestSemanticResult = result
                latestSemanticResultNanos = SystemClock.elapsedRealtimeNanos()
                if (navigationActive) {
                    requestLocalPlanRefresh(result)
                } else {
                    runOnUiThread { if (depthCameraEnabled) renderSemanticStatus(result) }
                }
            }

            override fun onError(message: String) {
                Log.e(TAG, "semantic segmenter error: $message")
                runOnUiThread {
                    listener.onSemanticOverlay(
                        "${BuildConfig.SEMANTIC_MODEL_NAME} 错误：$message", GuidanceLevel.DANGER)
                    if (navigationActive && !hasValidLocalPlanDisplay &&
                        semanticSegmenter?.modelPreparationStatus() != null) {
                        listener.onLocalPlan(waitingForFirstMap().toSnapshot())
                    }
                }
            }
        })
        semanticSegmenter?.initialize()

        renderDynamicHeadingCalibration()

        phonePoseTracker = PhonePoseTracker(context, object : PhonePoseTracker.Listener {
            override fun onDeclinationLocation(location: Location) {
                if (released) return
                NavigationRecording.safe { NavigationRecording.location(location, "declination") }
                updatePlaceSearchLocation(location)
                val accepted = declinationPosition.accept(
                    location.latitude,
                    location.longitude,
                    if (location.hasAccuracy()) location.accuracy else Float.NaN,
                    location.elapsedRealtimeNanos,
                    SystemClock.elapsedRealtimeNanos(),
                    location.provider)
                if (accepted) {
                    NavigationAudit.log(
                        "DECLINATION_POSITION source=${location.provider}" +
                            " accuracy=${location.accuracy} navigation_fix_unchanged=true")
                    tryAutoAlignedCalibration()
                }
            }

            override fun onHeading(headingDegrees: Float) {
                if (released) return
                NavigationRecording.safe { NavigationRecording.heading(headingDegrees) }
                currentHeading = headingDegrees
                latestHeadingNanos = SystemClock.elapsedRealtimeNanos()
                listener.onHeading(
                    headingDegrees,
                    String.format(Locale.CHINA, "朝向\n%.0f° %s", headingDegrees, cardinalDirection(headingDegrees)))

                updateNavigationGuidance()
            }

            override fun onLocation(location: Location) {
                if (released) return
                if (!location.latitude.isFinite() || Math.abs(location.latitude) > 90 ||
                    !location.longitude.isFinite() || Math.abs(location.longitude) > 180
                ) return
                NavigationAudit.log(
                    "LOCATION_ALIGNED source=${location.provider}" +
                        " accuracy=${location.accuracy} fix_ns=${location.elapsedRealtimeNanos}")
                NavigationRecording.safe { NavigationRecording.location(location, "navigation") }
                lastLocation = Location(location)
                pendingLocationSearchKeyword?.let { keyword ->
                    pendingLocationSearchKeyword = null
                    searchDestinationSuggestions(keyword)
                }
                listener.onLocation(
                    location,
                    String.format(
                        Locale.CHINA,
                        "位置\n%.6f, %.6f\n精度 %.0f m",
                        location.latitude,
                        location.longitude,
                        if (location.hasAccuracy()) location.accuracy else 0f))
                updateDynamicHeadingCalibration(location)
                updateNavigationGuidance()
            }

            override fun onLocationStatus(status: String) {
                if (released) return
                listener.onLocationStatus(status)
            }
        })
    }

    private fun getOrCreateDepthCameraContext(): RsContext = rsContext ?: RsContext().also { rs ->
        rsContext = rs
        rs.setDevicesChangedCallback(object : DeviceListener {
            override fun onDeviceAttach() = runOnUiThread {
                if (!depthCameraEnabled) return@runOnUiThread
                listener.onCameraStatus("深度相机已连接")
                startStreaming()
            }

            override fun onDeviceDetach() = runOnUiThread {
                if (!depthCameraEnabled) return@runOnUiThread
                colorPreviewGeneration++
                stopStreaming()
                listener.onDepthPreview(null)
                listener.onColorPreview(null)
                listener.onCameraStatus("深度相机已断开")
                listener.onGuidanceChanged("", GuidanceLevel.MUTED)
                renderVinsStatus(vinsInput.status())
            }
        })
    }

    fun setDepthCameraEnabled(enabled: Boolean) {
        if (released || depthCameraEnabled == enabled) return
        depthCameraEnabled = enabled
        if (enabled) semanticSegmenter?.selectSwinlCamera(false)
        clearGlassesDepth()
        depthCameraGeneration++
        colorPreviewGeneration++
        if (!enabled) stopStreaming()
        listener.onColorPreview(null)
        listener.onDepthPreview(null)
        listener.onDistances(formatDistance("左侧", Float.NaN), formatDistance("前方", Float.NaN),
            formatDistance("右侧", Float.NaN))
        listener.onFrameStatus("")
        latestSemanticResult = SemanticSegmenter.Result.waiting()
        latestSemanticResultNanos = 0L
        guidanceStabilizer.reset()
        guidanceTextComposer.reset()
        resetLocalPlanning()
        renderDirectionGuidance()
        if (enabled && activityResumed) refreshDepthCamera()
    }

    private var phoneCameraActive = false
    private var phoneHeading = Float.NaN
    private var phoneHeadingCandidate: GlassesSemanticMap.HeadingReference? = null
    private var phoneHeadingSamples = 0

    fun setPhoneCameraActive(active: Boolean) {
        if (phoneCameraActive != active) visionHints.cameraChanged()
        phoneCameraActive = active
        if (active) semanticSegmenter?.selectSwinlCamera(true)
        glassesGuidance.sourceLabel = if (active) "手机" else "眼镜"
        glassesGuidance.phoneCamera = active
        phoneHeading = Float.NaN
        resetPhoneHeadingCandidate()
    }

    fun glassesCaptureHeading(): Float = currentTrueNorthHeading()

    fun phoneCaptureHeading(magneticHeading: Float): Float = correctMagneticHeading(magneticHeading)

    fun phoneWarmupStep() = semanticSegmenter?.phoneWarmupStep() ?: 0

    fun phoneSemanticState(): PhoneSemanticState =
        semanticSegmenter?.phoneSemanticState() ?: PhoneSemanticState.LOADING

    fun retryPhoneSemanticModel() {
        if (phoneCameraActive && !released) semanticSegmenter?.retryPhoneSwinl()
    }

    fun offerPhoneVisionFrame(argb: IntArray, capturedAt: Long) {
        if (phoneCameraActive && activityResumed && !released) {
            visionHints.offerPhone(argb, MonocularDepth.WIDTH, MonocularDepth.HEIGHT, capturedAt)
        }
    }

    fun onPhoneViewDirection(imuTurn: Float, cameraToInertial: FloatArray?) {
        if (phoneCameraActive) glassesGuidance.observeViewDirection(imuTurn, cameraToInertial)
    }

    fun canPlanGlassesFrame(): Boolean =
        !released && !depthCameraEnabled && activityResumed &&
            semanticSegmenter?.canAcceptGlassesFrame(phoneCameraActive) == true

    fun startsPhoneSemanticBeforeDepth(): Boolean =
        phoneCameraActive && semanticSegmenter?.startsPhoneSemanticBeforeDepth() == true

    private var phoneMapDrawEvidence: FrameEvidence? = null
    private var phoneMapDrawHasRoute = false

    private val glassesPlanListener = SemanticSegmenter.GlassesPlanListener { projection, modelMs, planNs ->
        runOnUiThread {
            if (depthCameraEnabled || !activityResumed ||
                projection.view.evidence.generation != glassesGeneration ||
                projection.view.routeRevision != glassesRouteRevision) return@runOnUiThread
            val now = SystemClock.elapsedRealtime()
            if (!glassesGuidance.accept(projection, now) || !navigationActive) return@runOnUiThread
            showingGlassesHeldMap = false
            val plan = projection.result
            val evidence = projection.capture
            val source = if (phoneCameraActive) "手机" else "眼镜"
            val model = if (phoneCameraActive) semanticSegmenter?.phoneModelLabel() ?: "语义模型" else "Swin-L"
            if (modelMs >= 0) listener.onSemanticOverlay(
                "$source $model 语义与 Metric3D 深度 · 推理 ${modelMs} 毫秒", GuidanceLevel.MUTED)
            listener.onLocalPlanMetrics(
                String.format(Locale.CHINA, "${source}局部规划 %.1f 毫秒 · 采集至规划 %d 毫秒",
                    planNs / 1e6, evidence.ageMillis(now)), GuidanceLevel.MUTED)
            val display = glassesGuidance.visibleResult(projection)
            if (phoneCameraActive) {
                phoneMapDrawEvidence = evidence.takeIf {
                    display === plan && projection.displayGrid?.any { row -> row.any { it >= 0 } } == true
                }
                phoneMapDrawHasRoute = display.success && display.worldPath.isNotEmpty()
            }
            listener.onLocalPlan(if (display === plan) plan.toSnapshot(evidence) else display.toSnapshot())
            if (modelMs >= 0) {
                NavigationRecording.safe {
                    NavigationRecording.plan(plan, evidence, projection.view.evidence, planNs, true)
                }
            }
            renderDirectionGuidance()
        }
    }

    fun onPhonePose(capturedAt: Long, pose: GlassesPose?, heading: Float) {
        if (!phoneCameraActive || released || depthCameraEnabled || !activityResumed) return
        if (pose == null) {
            // A timestamp discontinuity invalidates the active pose, while the OctoMap remains available.
            glassesPoseGeneration = null
            glassesHeadingReference = null
            glassesHeadingAlignmentRequired = navigationActive
            resetPhoneHeadingCandidate()
            renderGlassesHeadingCalibration()
        }
        phoneHeading = heading
        val view = monocularView(capturedAt, pose, heading)
        glassesGuidance.observeView(view)
        semanticSegmenter?.updateGlassesView(view, glassesPlanListener)
        if (navigationActive) renderDirectionGuidance()
    }

    private fun monocularView(capturedAt: Long, pose: GlassesPose?, heading: Float): GlassesSemanticMap.View {
        if (pose != null && glassesPoseGeneration != pose.generation) {
            if (glassesPoseGeneration != null || phoneCameraActive) {
                glassesHeadingReference = null
                glassesHeadingAlignmentRequired = navigationActive
            }
            glassesPoseGeneration = pose.generation
            resetPhoneHeadingCandidate()
            if (navigationActive) renderGlassesHeadingCalibration()
        }
        if (phoneCameraActive && navigationActive && glassesHeadingAlignmentRequired) {
            tryAlignPhoneHeading(pose, heading)
        }
        val recording = if (phoneCameraActive) NavigationRecording.capture(NavigationRecording.PHONE, capturedAt) else null
        val evidence = FrameEvidence(capturedAt / 1000.0, glassesGeneration, capturedAt, recording)
        return GlassesSemanticMap.View(evidence, pose, if (glassesHeadingAlignmentRequired) Float.NaN else heading,
            glassesRouteBearing, navigationActive, glassesHeadingReference, phoneCameraActive,
            poseReceivedAt = SystemClock.elapsedRealtime(), routeBearingAt = glassesRouteBearingAt,
            routeRevision = glassesRouteRevision)
    }

    fun onGlassesDepth(frame: GlassesNavigationFrame) {
        if (released || depthCameraEnabled || !activityResumed) return
        if (phoneCameraActive) {
            val depth = frame.depth ?: return
            submitPhoneMappingFrame(frame, CompletableFuture.completedFuture(depth))
        } else {
            if (frame.phoneVins != null) return
            monocularView(frame.capturedAt, frame.pose, frame.heading).also {
                glassesGuidance.observe(it, obstacleObservation(frame.capturedAt, frame.sectors))
                semanticSegmenter?.updateGlassesView(it, glassesPlanListener)
                renderDirectionGuidance()
                val rgb = frame.rgb ?: return
                val depth = frame.depth ?: return
                val focal = frame.focalPx ?: return
                semanticSegmenter?.submitGlassesFrame(rgb, depth, focal, frame.focalY, frame.centerX,
                    frame.centerY, it, glassesPlanListener, null, 0)
            }
        }
    }

    fun submitPhoneMappingFrame(frame: GlassesNavigationFrame, depth: CompletableFuture<FloatArray>) {
        if (released || !phoneCameraActive || depthCameraEnabled || !activityResumed || !navigationActive) return
        val tracker = frame.phoneVins ?: return
        if (!tracker.isCurrentGeneration(frame.vinsGeneration)) return
        if (frame.rgb == null && frame.phoneArgb == null) return
        val focal = frame.focalPx ?: return
        val capture = GlassesSemanticMap.View(
            FrameEvidence(frame.capturedAt / 1000.0, glassesGeneration, frame.capturedAt,
                frame.recordingSegment, frame.cameraFrameNumber, frame.captureNanos),
            null, frame.heading, glassesRouteBearing, navigationActive, null, true,
            routeBearingAt = glassesRouteBearingAt, routeRevision = glassesRouteRevision)
        if (glassesGuidance.currentView == null) {
            glassesGuidance.observeView(capture)
            semanticSegmenter?.updateGlassesView(capture, glassesPlanListener)
        }
        semanticSegmenter?.submitGlassesFrame(frame.rgb, frame.phoneArgb, depth, focal, frame.focalY, frame.centerX,
            frame.centerY, capture, glassesPlanListener, tracker, frame.vinsGeneration)
    }

    fun onGlassesObstacleDepth(capturedAt: Long, sectors: FloatArray?, imuTurn: Float = Float.NaN,
                               cameraToInertial: FloatArray? = null) {
        if (released || depthCameraEnabled || !activityResumed) return
        val depth = obstacleObservation(capturedAt, sectors, imuTurn, cameraToInertial)
        glassesGuidance.observeDepth(capturedAt, depth)
        if (!phoneCameraActive) {
            val cue = glassesGuidance.previewCue(SystemClock.elapsedRealtime())
            if (cue != GlassesObstacleGuidance.Cue.STOP && cue != GlassesObstacleGuidance.Cue.UNAVAILABLE) return
        }
        renderDirectionGuidance()
    }

    private fun obstacleObservation(capturedAt: Long, sectors: FloatArray?, imuTurn: Float = Float.NaN,
                                    cameraToInertial: FloatArray? = null) = sectors?.let {
        GlassesObstacleGuidance.Observation(it[0], it[1], it[2], capturedAt, imuTurn, cameraToInertial)
    }

    fun clearGlassesDepth() {
        glassesGeneration++
        showingGlassesHeldMap = false
        glassesHeadingAlignmentRequired = !depthCameraEnabled && navigationActive &&
            (glassesHeadingAlignmentRequired || glassesPoseGeneration != null)
        glassesHeadingReference = null
        glassesPoseGeneration = null
        resetPhoneHeadingCandidate()
        semanticSegmenter?.clearGlassesMap()
        val hadPlan = glassesGuidance.clearView()
        if (!released && !depthCameraEnabled) {
            if (navigationActive) renderGlassesHeadingCalibration()
            if (hadPlan && navigationActive) listener.onLocalPlan(
                LocalPlanner.PathResult.waiting("等待${glassesGuidance.sourceLabel}局部规划").toSnapshot())
            renderDirectionGuidance()
        }
    }

    private fun relativeGlassesTarget(heading: Float): Float =
        DynamicHeadingCalibrator.normalizeDegrees((glassesRouteBearing - heading).toDouble()).toFloat()

    fun setGlassesObstaclePreviewEnabled(enabled: Boolean) {
        glassesObstaclePreviewEnabled = enabled
        renderDirectionGuidance()
    }

    private fun refreshDepthCamera() {
        if (!depthCameraEnabled || !hasCameraPermission()) return
        try {
            RsContext.init(context.applicationContext)
            com.intel.realsense.librealsense.UsbUtilities.grantUsbPermissionIfNeeded(context)
            val devices = getOrCreateDepthCameraContext().queryDevices()
            try {
                if (devices.deviceCount > 0) startStreaming()
                else listener.onCameraStatus("深度相机未连接")
            } finally {
                devices.close()
            }
        } catch (error: Exception) {
            listener.onCameraStatus("相机检测失败: ${error.message}")
        }
    }

    fun visionHintSettings(): VisionHintSettings {
        val storedModel = visionPreferences.getString(VISION_MODEL, BuildConfig.QWEN_MODEL)
            .orEmpty().trim()
        // The current business-space key was verified with qwen3-vl-plus. Always migrate
        // old or manually entered model names so a stale preference cannot reintroduce 404.
        val model = DEFAULT_VISION_MODEL
        if (storedModel != DEFAULT_VISION_MODEL) {
            visionPreferences.edit().putString(VISION_MODEL, DEFAULT_VISION_MODEL).apply()
        }
        val storedEndpoint = visionPreferences.getString(VISION_ENDPOINT, BuildConfig.QWEN_ENDPOINT)
            .orEmpty().trim()
        // The supplied business-space key is provisioned on this regional compatible endpoint.
        // Migrate an endpoint saved by an older APK as well; otherwise a valid model can still
        // produce a misleading HTTP 404 from the old route.
        val endpoint = DEFAULT_VISION_ENDPOINT
        if (storedEndpoint != endpoint) {
            visionPreferences.edit().putString(VISION_ENDPOINT, endpoint).apply()
        }
        return VisionHintSettings(
            enabled = visionPreferences.getBoolean(VISION_ENABLED, true),
            key = visionPreferences.getString(VISION_KEY, BuildConfig.QWEN_KEY).orEmpty()
                .ifBlank { BuildConfig.LLM_VISUAL_API_KEY },
            endpoint = endpoint,
            model = model
        )
    }

    fun updateVisionHintSettings(settings: VisionHintSettings) {
        val endpoint = DEFAULT_VISION_ENDPOINT
        val normalized = settings.copy(
            key = settings.key.trim(),
            endpoint = endpoint,
            model = DEFAULT_VISION_MODEL)
        visionPreferences.edit()
            .putBoolean(VISION_ENABLED, normalized.enabled)
            .putString(VISION_KEY, normalized.key)
            .putString(VISION_ENDPOINT, normalized.endpoint)
            .putString(VISION_MODEL, normalized.model)
            .apply()
        visionHints.configure(
            normalized.key, normalized.endpoint, normalized.model, normalized.enabled)
        listener.onVisionHints(
            if (normalized.enabled) "左侧：无\n左前方：无\n正前方：无\n右前方：无\n右侧：无" else "",
            if (normalized.enabled) "等待彩色画面" else "已关闭",
            normalized.enabled)
        renderDirectionGuidance()
    }

    // ---------------------------------------------------------------------
    // Permissions (actual requestPermissions calls stay with the host)
    // ---------------------------------------------------------------------

    fun hasCameraPermission(): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
            PackageManager.PERMISSION_GRANTED

    fun hasLocationPermission(): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED

    fun onCameraPermissionGranted() {
        if (activityResumed) refreshDepthCamera()
    }

    fun onLocationPermissionGranted() {
        phonePoseTracker?.start()
    }

    private fun cardinalDirection(headingDegrees: Float): String {
        val directions = arrayOf("北", "东北", "东", "东南", "南", "西南", "西", "西北")
        val index = Math.round(headingDegrees / 45f) % directions.size
        return directions[if (index < 0) index + directions.size else index]
    }

    // ---------------------------------------------------------------------
    // Lifecycle
    // ---------------------------------------------------------------------

    @Synchronized
    fun onResume() {
        com.elabrador.mobilenavigation.archive.NavigationArchive.event("app_foreground",NavigationRecording.j())
        activityResumed = true
        visionHints.setForeground(true)
        refreshDepthCamera()
        phonePoseTracker?.start()
    }

    fun onPause() {
        com.elabrador.mobilenavigation.archive.NavigationArchive.event("app_background",NavigationRecording.j("navigation_keeps_running",navigationActive))
        visionHints.setForeground(false)
        colorPreviewGeneration++
        listener.onColorPreview(null)
        synchronized(this) {
            activityResumed = false
        }
        // Keep the navigation pipeline alive while the screen is off or another
        // app is briefly foregrounded. It is explicitly stopped in onDestroy or
        // when the user ends navigation.
        if (!navigationActive) {
            stopStreaming()
            phonePoseTracker?.stop()
        }
        clearGlassesDepth()
        listener.onDepthPreview(null)
        if (!navigationActive) localPlanHandler.removeCallbacksAndMessages(null)
    }

    fun onDestroy() {
        if (released) return
        released = true
        visionHints.close()
        mainHandler.removeCallbacksAndMessages(null)
        colorPreviewGeneration++
        listener.onColorPreview(null)
        releaseNavigationWakeLock()
        stopStreaming()
        rsContext?.close()
        rsContext = null
        amapRouteClient?.close()
        amapRouteClient = null
        semanticSegmenter?.close()
        semanticSegmenter = null
        searchHandler.removeCallbacksAndMessages(null)
        localPlanHandler.removeCallbacksAndMessages(null)
        vinsExecutor.shutdownNow()
        vinsEstimatorExecutor.shutdownNow()
        localPlanExecutor.shutdownNow()
        phonePoseTracker?.stop()
        phonePoseTracker = null
    }

    // ---------------------------------------------------------------------
    // Destination search / route planning / navigation control
    // ---------------------------------------------------------------------

    fun searchDestination(query: String) {
        val keyword = query.trim()
        destinationGeneration++
        selectedDestination = null
        pendingLocationSearchKeyword = null
        scheduleDestinationSearch(keyword)
    }

    private fun scheduleDestinationSearch(keyword: String) {
        pendingDestinationSearch?.let { searchHandler.removeCallbacks(it) }
        if (keyword.length < 2) {
            listener.onSuggestions(emptyList())
            return
        }
        val runnable = Runnable { searchDestinationSuggestions(keyword) }
        pendingDestinationSearch = runnable
        searchHandler.postDelayed(runnable, 500L)
    }

    private fun usableForPlaceSearch(location: Location?): Boolean =
        location != null && PlaceSearchPosition.usable(
            location.latitude,
            location.longitude,
            if (location.hasAccuracy()) location.accuracy else Float.NaN,
            location.elapsedRealtimeNanos,
            SystemClock.elapsedRealtimeNanos())

    private fun placeSearchOrigin(): Location? {
        lastLocation?.let { return Location(it) }
        return destinationSearchLocation?.takeIf(::usableForPlaceSearch)?.let(::Location)
    }

    private fun updatePlaceSearchLocation(location: Location) {
        if (!usableForPlaceSearch(location)) return
        val previous = destinationSearchLocation
        if (previous != null && location.elapsedRealtimeNanos <= previous.elapsedRealtimeNanos) return
        destinationSearchLocation = Location(location)
        pendingLocationSearchKeyword?.let { keyword ->
            pendingLocationSearchKeyword = null
            scheduleDestinationSearch(keyword)
        }
    }

    private fun searchDestinationSuggestions(keyword: String) {
        val key = amapWebKey.trim()
        if (key.isEmpty()) {
            listener.onRouteStatus("输入高德 Key 后显示附近地点")
            return
        }
        val location = placeSearchOrigin()
        if (location == null) {
            listener.onRouteStatus("等待手机定位后显示附近地点")
            pendingLocationSearchKeyword = keyword
            return
        }

        val searchGeneration = destinationGeneration
        amapRouteClient?.searchNearby(key, location, keyword, object : AmapRouteClient.SearchCallback {
            override fun onSuccess(suggestions: MutableList<AmapRouteClient.PlaceSuggestion>) {
                runOnUiThread {
                    if (searchGeneration != destinationGeneration || released) return@runOnUiThread
                    listener.onSuggestions(suggestions.map {
                        PlaceSuggestion(it.name, it.address, it.latitude, it.longitude, it.distanceMeters)
                    })
                }
            }

            override fun onError(message: String) {
                runOnUiThread {
                    if (searchGeneration == destinationGeneration && !released) {
                        listener.onRouteStatus(message)
                    }
                }
            }
        })
    }

    /** Mirrors MainActivity's selectDestinationSuggestion: records the choice and starts routing. */
    fun selectSuggestion(suggestion: PlaceSuggestion) {
        pendingDestinationSearch?.let { searchHandler.removeCallbacks(it) }
        selectedDestination = AmapRouteClient.PlaceSuggestion(
            suggestion.name, suggestion.address, suggestion.latitude,
            suggestion.longitude, suggestion.distanceMeters)
        planRoute(suggestion.name)
    }

    /**
     * Mirrors MainActivity's planWalkingRoute. [destinationTextIfNoSuggestionSelected] is used
     * only when [selectSuggestion] was not called first (free-text destination entry).
     */
    fun planRoute(destinationTextIfNoSuggestionSelected: String) {
        val key = amapWebKey.trim()
        val destination = destinationTextIfNoSuggestionSelected.trim()
        if (key.isEmpty()) {
            listener.onRouteStatus("请输入高德 Web 服务 Key")
            listener.onNavigationStartFailed("route_key_unavailable")
            return
        }
        if (destination.isEmpty()) {
            listener.onRouteStatus("请输入目的地名称或完整地址")
            listener.onNavigationStartFailed("destination_empty")
            return
        }
        val location = lastLocation
        if (location == null) {
            listener.onRouteStatus("尚未获得手机定位，请到室外等待定位")
            listener.onNavigationStartFailed("start_location_unavailable")
            return
        }

        stopNavigationAndClearRoute()
        val requestGeneration = destinationGeneration
        listener.onRouteStatus("正在查询目的地和步行路线…")
        val callback = object : AmapRouteClient.Callback {
            override fun onSuccess(result: AmapRouteClient.RouteResult) {
                runOnUiThread {
                    if (requestGeneration != destinationGeneration || released) return@runOnUiThread
                    currentRoute = result
                    routeFollower.setRoute(result)
                    resetLocalPlanning()
                    listener.onRouteStatus(String.format(
                        Locale.CHINA,
                        "%s\n步行 %.2f km，约 %d 分钟\n路线已就绪",
                        result.destinationName,
                        result.distanceMeters / 1000f,
                        max(1, Math.round(result.durationSeconds / 60f))))
                    // A place suggestion selection completes route planning and starts navigation.
                    toggleNavigation()
                }
            }

            override fun onError(message: String) {
                runOnUiThread {
                    if (requestGeneration != destinationGeneration || released) return@runOnUiThread
                    listener.onRouteStatus("$message；可重新选择地点重试")
                    listener.onNavigationStartFailed("route_request_failed: $message")
                }
            }
        }
        val suggestion = selectedDestination
        if (amapRouteClient == null) {
            listener.onRouteStatus("路线服务尚未就绪")
            listener.onNavigationStartFailed("route_client_unavailable")
            return
        }
        if (suggestion != null) {
            amapRouteClient?.planWalkingRoute(key, location, suggestion, callback)
        } else {
            amapRouteClient?.planWalkingRoute(key, location, destination, callback)
        }
    }

    private fun toggleNavigation() {
        if (navigationActive) {
            endNavigation()
            return
        }
        if (currentRoute == null || !routeFollower.hasRoute()) {
            listener.onNavigationStatus("请先规划一条步行路线", true)
            listener.onNavigationStartFailed("route_unavailable")
            return
        }
        if (lastLocation == null) {
            listener.onNavigationStatus("等待手机定位后才能开始导航", true)
            listener.onNavigationStartFailed("start_location_unavailable")
            return
        }
        navigationActive = true
        guidanceStabilizer.reset()
        guidanceTextComposer.reset()
        val wakeLock = navigationWakeLock
        if (wakeLock != null && !wakeLock.isHeld) {
            wakeLock.acquire()
        }
        listener.onGuidanceChanged("", GuidanceLevel.MUTED)
        requestLocalPlanRefresh()
        listener.onNavigationStarted()
        if (SOURCE_SWINL) listener.onLocalPlan(waitingForFirstMap().toSnapshot())
        NavigationRecording.safe {
            NavigationRecording.route(currentRoute)
            lastLocation?.let { NavigationRecording.location(Location(it), "navigation_start") }
            com.elabrador.mobilenavigation.archive.NavigationArchive.event("outdoor_navigation_started", NavigationRecording.j(
                "location", lastLocation?.let { NavigationRecording.j("latitude", it.latitude, "longitude", it.longitude,
                    "coordinate_system", "WGS84", "accuracy_m", if (it.hasAccuracy()) it.accuracy else null,
                    "fix_unix_ms", it.time, "fix_elapsed_ns", it.elapsedRealtimeNanos) },
                "calibration", dynamicHeadingCalibrator.status(), "calibration_quality", dynamicHeadingCalibrator.qualityDetails(),
                "phone_semantic_ready", if (phoneCameraActive) semanticSegmenter?.canAcceptGlassesFrame(true) else null))
        }
        updateNavigationGuidance()
    }

    /** 用户手动点击"结束导航"：清空路线状态，并通知上层推进到计划的下一阶段 */
    fun endNavigation() {
        stopNavigationAndClearRoute()
        listener.onGuidanceChanged("", GuidanceLevel.MUTED)
        listener.onNavigationEnded()
    }

    /** 有新的导航阶段/计划下发时调用：清空上一次路线与导航状态，不触发 onNavigationEnded 语义
     * （该回调专用于"用户点击结束导航"并据此推进计划，与"重新下发指令需要重置状态"语义不同）。 */
    fun resetForRestart() {
        stopNavigationAndClearRoute()
    }

    /**
     * 仅清空导航/路线内部状态，不回调 [Listener.onNavigationEnded]——该回调会被上层解读为
     * "用户点击了结束导航" 并据此推进多阶段计划，而这里也被 [planRoute] 在规划新路线前用来
     * 重置上一次的路线状态，两者语义不同，不能共用同一个通知。
     */
    private fun stopNavigationAndClearRoute() {
        destinationGeneration++
        automaticRerouteInFlight = false
        lastAutomaticRerouteRequestMillis = -AUTOMATIC_REROUTE_MIN_INTERVAL_MS
        guidanceStabilizer.reset()
        guidanceTextComposer.reset()
        navigationActive = false
        releaseNavigationWakeLock()
        listener.onGuidanceChanged("", GuidanceLevel.MUTED)
        resetLocalPlanning()
        currentRoute = null
        routeFollower.clear()
    }

    private fun releaseNavigationWakeLock() {
        val wakeLock = navigationWakeLock
        if (wakeLock != null && wakeLock.isHeld) {
            wakeLock.release()
        }
    }

    private fun hasNavigationLocation(): Boolean = lastLocation != null

    private fun updateNavigationGuidance() {
        val location = lastLocation
        if (!navigationActive || location == null || !routeFollower.hasRoute()) return
        val guidance = routeFollower.update(
            location.latitude,
            location.longitude,
            if (location.hasAccuracy()) location.accuracy else Float.NaN,
            Float.NaN,
            location.elapsedRealtimeNanos)
        maybeRequestAutomaticReroute(location)
        glassesRouteBearing = guidance?.targetBearingDegrees ?: Float.NaN
        glassesRouteBearingAt = if (glassesRouteBearing.isFinite()) SystemClock.elapsedRealtime() else -1L
        if (guidance == null) {
            listener.onNavigationStatus(routeFollower.waitingReason(), true)
            return
        }

        val pose = latestVinsPose
        val cameraRelativeTarget =
            dynamicHeadingCalibrator.relativeTargetDegrees(guidance.targetBearingDegrees, pose)
        val cameraTarget =
            if (!depthCameraEnabled) {
                val relative = relativeGlassesTarget(if (phoneCameraActive) phoneHeading else currentTrueNorthHeading())
                if (glassesHeadingAlignmentRequired) "等待${glassesGuidance.sourceLabel}方向重新标定"
                else if (relative.isFinite()) String.format(Locale.CHINA, "%s局部目标 %+.0f°", glassesGuidance.sourceLabel, relative)
                else "等待手机朝向"
            } else if (dynamicHeadingCalibrator.isReady() && cameraRelativeTarget.isFinite()) {
                String.format(Locale.CHINA, "D455 局部目标 %+.0f°", cameraRelativeTarget)
            } else {
                dynamicHeadingCalibrator.status()
            }
        val deviation = if (guidance.offRoute) {
            String.format(Locale.CHINA, "\n偏离路线约 %d 米", guidance.crossTrackMeters)
        } else ""
        val semanticWarning = if (depthCameraEnabled && latestSemanticResult.isNotWalkable) {
            String.format(
                Locale.CHINA, "\n%s：%s（%.0f%%），不可通行",
                BuildConfig.SEMANTIC_MODEL_NAME,
                latestSemanticResult.label,
                latestSemanticResult.areaRatio * 100f)
        } else ""
        listener.onNavigationStatus(
            String.format(
                Locale.CHINA,
                "剩余 %s · 距下一步 %s\n%s\n目标方位 %.0f° · %s%s%s",
                formatNavigationDistance(guidance.remainingMeters),
                formatNavigationDistance(guidance.distanceToInstructionMeters),
                guidance.instruction,
                guidance.targetBearingDegrees,
                cameraTarget,
                deviation,
                semanticWarning),
            true)

        if (guidance.arrived) {
            NavigationRecording.safe { com.elabrador.mobilenavigation.archive.NavigationArchive.event("destination_arrived", NavigationRecording.j("remaining_m",guidance.remainingMeters,"accuracy_m",location.accuracy)) }
            Log.i(
                TAG,
                "Arrived at destination: remainingMeters=${guidance.remainingMeters}," +
                    " gpsAccuracyMeters=${location.accuracy}")
            navigationActive = false
            releaseNavigationWakeLock()
            guidanceStabilizer.reset()
            guidanceTextComposer.reset()
            resetLocalPlanning()
            listener.onArrived()
            listener.onGuidanceChanged("", GuidanceLevel.MUTED)
        }
    }

    /** Returns the fresh phone compass heading corrected from magnetic to true north. */
    private fun currentTrueNorthHeading(): Float {
        if (!currentHeading.isFinite() || latestHeadingNanos == 0L ||
            SystemClock.elapsedRealtimeNanos() - latestHeadingNanos > TimeUnit.SECONDS.toNanos(2)
        ) return Float.NaN
        return correctMagneticHeading(currentHeading)
    }

    private fun correctMagneticHeading(heading: Float): Float {
        if (!heading.isFinite() || !declinationPosition.fresh(SystemClock.elapsedRealtimeNanos())) return Float.NaN
        val field = GeomagneticField(
            declinationPosition.latitude.toFloat(),
            declinationPosition.longitude.toFloat(),
            0f,
            System.currentTimeMillis())
        return DynamicHeadingCalibrator.normalizeDegrees(
            (heading + field.declination).toDouble()).toFloat()
    }

    private fun formatNavigationDistance(meters: Int): String {
        if (meters < 1000) {
            return String.format(Locale.CHINA, "%d 米", meters)
        }
        return String.format(Locale.CHINA, "%.1f 公里", meters / 1000f)
    }

    // ---------------------------------------------------------------------
    // Heading calibration
    // ---------------------------------------------------------------------

    fun calibrateHeading() {
        if (phoneCameraActive) return
        if (!depthCameraEnabled) {
            calibrateGlassesHeading()
            return
        }
        manualRecalibrationRequired = false
        dynamicHeadingCalibrator.startAutoAligned()
        NavigationRecording.safe { com.elabrador.mobilenavigation.archive.NavigationArchive.event("heading_calibration_requested", NavigationRecording.j()) }
        tryAutoAlignedCalibration()
        renderDynamicHeadingCalibration()
        resetLocalPlanning()
        requestLocalPlanRefresh()
    }

    private fun resetPhoneHeadingCandidate() {
        phoneHeadingCandidate = null
        phoneHeadingSamples = 0
    }

    private fun tryAlignPhoneHeading(pose: GlassesPose?, heading: Float) {
        if (pose == null || !heading.isFinite()) {
            resetPhoneHeadingCandidate()
            return
        }
        val sample = GlassesSemanticMap.HeadingReference(pose, heading)
        val previous = phoneHeadingCandidate
        if (previous == null || !GlassesSemanticMap.headingsAgree(previous, sample)) {
            phoneHeadingCandidate = sample
            phoneHeadingSamples = 1
            return
        }
        if (++phoneHeadingSamples < 3) return
        glassesHeadingReference = sample
        glassesHeadingAlignmentRequired = false
        resetPhoneHeadingCandidate()
        renderGlassesHeadingCalibration("手机后摄方向已自动标定")
        Log.i("PhonePose", "heading_aligned generation=${pose.generation} automatic=true")
    }

    private fun calibrateGlassesHeading() {
        if (!navigationActive || !glassesHeadingAlignmentRequired) return
        val view = glassesGuidance.currentView
        val pose = view?.pose
        if (pose == null || !view.evidence.fresh(SystemClock.elapsedRealtime())) {
            renderGlassesHeadingCalibration("等眼镜定位恢复后，再对齐手机顶部与眼镜视线。")
            return
        }
        val heading = currentTrueNorthHeading()
        if (!heading.isFinite()) {
            renderGlassesHeadingCalibration("正在等待有效的手机真北朝向，稍后再点重新标定。")
            return
        }
        val reference = GlassesSemanticMap.HeadingReference(pose, heading)
        glassesHeadingReference = reference
        glassesHeadingAlignmentRequired = false
        renderGlassesHeadingCalibration("眼镜方向已标定")
        val aligned = view.copy(heading = heading, headingReference = reference)
        glassesGuidance.observe(aligned, glassesGuidance.observation)
        semanticSegmenter?.updateGlassesView(aligned, glassesPlanListener)
    }

    private fun renderGlassesHeadingCalibration(message: String? = null) {
        val display = message ?: if (glassesHeadingAlignmentRequired) {
            if (phoneCameraActive) "正在自动对齐手机后摄方向，请将后摄朝向前方。"
            else "请让手机顶部与眼镜视线同向，再点重新标定。"
        } else ""
        listener.onCalibrationStatus(display, glassesHeadingReference != null, glassesHeadingAlignmentRequired)
    }

    private fun updateDynamicHeadingCalibration(location: Location) {
        tryAutoAlignedCalibration()
    }

    private fun tryAutoAlignedCalibration() {
        if (manualRecalibrationRequired) return
        if (dynamicHeadingCalibrator.isReady()) return
        val headingAge = if (latestHeadingNanos == 0L) Long.MAX_VALUE else
            SystemClock.elapsedRealtimeNanos() - latestHeadingNanos
        if (dynamicHeadingCalibrator.updateAutoAligned(
                currentTrueNorthHeading(), latestVinsPose, headingAge, System.currentTimeMillis())) {
            NavigationAudit.log(
                "CALIBRATION_AUTO_ALIGNED ready=true ${dynamicHeadingCalibrator.status()}")
            requestLocalPlanRefresh()
            renderDynamicHeadingCalibration()
        }
    }

    private fun renderDynamicHeadingCalibration() {
        if (!depthCameraEnabled) return
        val ready = dynamicHeadingCalibrator.isReady()
        var text = dynamicHeadingCalibrator.status() + "\n" +
            dynamicHeadingCalibrator.qualityDetails()
        if (!ready) {
            text += "\n" + if (declinationPosition.fresh(SystemClock.elapsedRealtimeNanos())) {
                "真北修正位置已就绪（${declinationPosition.provider}）"
            } else {
                "等待真北修正位置：可使用网络定位，无需高精度 GPS"
            }
        }
        if (manualRecalibrationRequired) {
            text += "\nVINS 已重置：请让手机顶部与 D455F 镜头同向，然后点击重新标定"
        }
        if (text != lastRecordedCalibration) {
            lastRecordedCalibration = text
            NavigationRecording.safe { com.elabrador.mobilenavigation.archive.NavigationArchive.event("heading_calibration", NavigationRecording.j("ready",ready,"recalibration_required",manualRecalibrationRequired,"details",text)) }
        }
        listener.onCalibrationStatus(text, ready, manualRecalibrationRequired)
    }

    /**
     * Recover from a sustained GPS/route mismatch without forcing the user to end navigation.
     * RouteFollower rejects short-lived jumps first.  This method only runs after several
     * coherent fixes remain unmatched for three seconds, keeps at most one request in flight,
     * and rate-limits failures.
     */
    private fun maybeRequestAutomaticReroute(location: Location) {
        if (!navigationActive || !routeFollower.shouldRequestAutomaticReroute() ||
            automaticRerouteInFlight || released
        ) return

        val now = SystemClock.elapsedRealtime()
        val fixAgeNanos = SystemClock.elapsedRealtimeNanos() - location.elapsedRealtimeNanos
        if (fixAgeNanos < 0L || fixAgeNanos > TimeUnit.SECONDS.toNanos(5)) return
        if (now - lastAutomaticRerouteRequestMillis < AUTOMATIC_REROUTE_MIN_INTERVAL_MS) return
        val route = currentRoute ?: return
        val routeClient = amapRouteClient ?: return
        val key = amapWebKey.trim()
        if (key.isEmpty()) return

        val destination = selectedDestination ?: AmapRouteClient.PlaceSuggestion(
            route.destinationName,
            "",
            route.destinationLatitude,
            route.destinationLongitude,
            0)
        val requestGeneration = destinationGeneration
        automaticRerouteInFlight = true
        lastAutomaticRerouteRequestMillis = now
        NavigationAudit.log(
            "AUTO_REROUTE_REQUEST accuracy=${if (location.hasAccuracy()) location.accuracy else Float.NaN}" +
                " destination=${route.destinationName}")
        listener.onRouteStatus("定位持续偏离当前路线，正在自动更新步行路线…")

        routeClient.planWalkingRoute(key, Location(location), destination,
            object : AmapRouteClient.Callback {
                override fun onSuccess(result: AmapRouteClient.RouteResult) {
                    runOnUiThread {
                        automaticRerouteInFlight = false
                        if (requestGeneration != destinationGeneration || released ||
                            !navigationActive
                        ) return@runOnUiThread
                        currentRoute = result
                        routeFollower.setRoute(result)
                        NavigationRecording.safe { NavigationRecording.route(result) }
                        resetLocalPlanning(automaticReroute = true)
                        requestLocalPlanRefresh()
                        NavigationAudit.log(
                            "AUTO_REROUTE_SUCCESS distance=${result.distanceMeters}" +
                                " steps=${result.steps.size}")
                        listener.onRouteStatus(String.format(
                            Locale.CHINA,
                            "%s\n路线已根据当前位置自动更新 · 剩余 %.2f km",
                            result.destinationName,
                            result.distanceMeters / 1000f))
                        updateNavigationGuidance()
                    }
                }

                override fun onError(message: String) {
                    runOnUiThread {
                        automaticRerouteInFlight = false
                        if (requestGeneration != destinationGeneration || released ||
                            !navigationActive
                        ) return@runOnUiThread
                        NavigationAudit.log("AUTO_REROUTE_FAILURE message=$message")
                        listener.onRouteStatus("自动路线更新暂未成功，系统将继续尝试")
                    }
                }
            })
    }

    // ---------------------------------------------------------------------
    // RealSense streaming
    // ---------------------------------------------------------------------

    @Synchronized
    private fun startStreaming() {
        if (released || !depthCameraEnabled || (!activityResumed && !navigationActive) || !hasCameraPermission()) {
            return
        }
        val existing = streamingThread
        if (existing != null && existing.isAlive) {
            if (!streaming.get()) restartStreamingWhenStopped = true
            return
        }
        restartStreamingWhenStopped = false
        streaming.set(true)
        val generation = depthCameraGeneration
        val thread = Thread({ streamDepth(generation) }, "realsense-depth")
        streamingThread = thread
        thread.start()
    }

    @Synchronized
    private fun stopStreaming() {
        restartStreamingWhenStopped = false
        streaming.set(false)
        streamingThread?.interrupt()
    }

    private fun isDepthCameraCurrent(generation: Long): Boolean =
        depthCameraEnabled && generation == depthCameraGeneration

    private fun streamDepth(generation: Long) {
        RuntimeRecordingConfiguration.observe("camera_state", NavigationRecording.j("available", false,
            "state", "starting", "reason", "stream_initialization_in_progress"))
        val pipeline = Pipeline()
        val videoFrames = ArrayBlockingQueue<FrameSet>(VIDEO_FRAME_QUEUE_CAPACITY)
        val droppedVideoFrames = AtomicLong()
        vinsTimestampMapper.reset()
        // RealSense SDK classes (Config, Align, PipelineProfile, ...) and this file's own
        // VerifiedDepthAligner/SingleFrameWorker implement only java.lang.AutoCloseable, not
        // java.io.Closeable, so Kotlin's Closeable-bound `use {}` does not apply to them.
        // Every try-with-resources block from MainActivity is ported as an explicit
        // try/finally nest instead, closing in the same reverse-declaration order Java would.
        try {
            val config = Config()
            try {
                // The source tracker consumes every camera frame and only publishes
                // features at 10 Hz. At 15 FPS, fast turns doubled the optical-flow
                // displacement and collapsed inter-frame feature overlap.
                config.enableStream(StreamType.DEPTH, -1, VIDEO_WIDTH, VIDEO_HEIGHT, StreamFormat.Z16, VIDEO_FPS)
                config.enableStream(StreamType.COLOR, -1, VIDEO_WIDTH, VIDEO_HEIGHT, StreamFormat.RGB8, VIDEO_FPS)
                config.enableStream(StreamType.GYRO, -1, 0, 0, StreamFormat.MOTION_XYZ32F, 200)
                config.enableStream(StreamType.ACCEL, -1, 0, 0, StreamFormat.MOTION_XYZ32F, 100)

                val callback = FrameCallback { incoming ->
                    try {
                        if (incoming == null || !streaming.get() || !isDepthCameraCurrent(generation)) return@FrameCallback
                        if (incoming.`is`(Extension.MOTION_FRAME)) {
                            collectVinsImu(incoming)
                        } else if (incoming.`is`(Extension.COMPOSITE_FRAME)) {
                            val retained = incoming.`as`<FrameSet>(Extension.COMPOSITE_FRAME).clone()
                            if (!videoFrames.offer(retained)) {
                                retained.close()
                                val dropped = droppedVideoFrames.incrementAndGet()
                                if (dropped == 1L || dropped % 15L == 0L) {
                                    Log.w(TAG, "VINS_VIDEO_DROP count=$dropped queue=${videoFrames.size}")
                                }
                            }
                        }
                    } catch (error: Exception) {
                        Log.e(TAG, "RealSense callback failed", error)
                    }
                }

                imuWatchdog.onStreamStart(SystemClock.elapsedRealtime())
                val profile: PipelineProfile = pipeline.start(config, callback)
                try {
                    val align = Align(StreamType.COLOR)
                    try {
                        val verifiedAlign = VerifiedDepthAligner()
                        try {
                            val depthWorker = SingleFrameWorker()
                            try {
                                val colorIntrinsic = initializeVins(profile)
                                runOnUiThread { if (isDepthCameraCurrent(generation)) listener.onCameraStatus("深度相机运行中") }
                                var frameCount = 0L
                                val semanticCaptureCount = AtomicLong()
                                var consecutiveVideoTimeouts = 0

                                while (streaming.get() && isDepthCameraCurrent(generation) && !Thread.currentThread().isInterrupted) {
                                    val queued = videoFrames.poll(1000, TimeUnit.MILLISECONDS)
                                    if (queued == null) {
                                        consecutiveVideoTimeouts++
                                        if (consecutiveVideoTimeouts >= 5) {
                                            throw IllegalStateException("连续 5 秒未收到深度视频帧，请重插相机")
                                        }
                                        continue
                                    }
                                    consecutiveVideoTimeouts = 0
                                    if (navigationActive && activityResumed &&
                                        imuWatchdog.shouldRestart(SystemClock.elapsedRealtime())) {
                                        queued.close()
                                        NavigationAudit.log("D455_IMU_INTERRUPTED action=restart_camera")
                                        RuntimeRecordingConfiguration.observe("camera_state", NavigationRecording.j(
                                            "available", false, "state", "restarting", "reason", "d455_imu_timeout"))
                                        synchronized(this) {
                                            if (streaming.get()) restartStreamingWhenStopped = true
                                        }
                                        runOnUiThread {
                                            if (isDepthCameraCurrent(generation)) listener.onCameraStatus("相机惯性数据中断，正在重新连接")
                                        }
                                        break
                                    }
                                    val frames = queued
                                    val colorFrame: Frame? = frames.first(StreamType.COLOR)
                                    try {
                                        frameCount++
                                        var rgb: ByteArray? = null
                                        val intrinsic: Intrinsic? = colorIntrinsic
                                        var imageTime = Double.NaN
                                        var colorWidth = 0
                                        var colorHeight = 0
                                        var colorStride = 0
                                        var recording: NavigationRecording.CameraSegment? = null
                                        if (colorFrame != null) {
                                            val color = colorFrame.`as`<VideoFrame>(Extension.VIDEO_FRAME)
                                            logColorFrameMetadata(colorFrame, frameCount)
                                            colorWidth = color.width
                                            colorHeight = color.height
                                            colorStride = color.stride
                                            val frameRgb = ByteArray(color.dataSize)
                                            color.getData(frameRgb)
                                            updateColorPreview(frameRgb, colorWidth, colorHeight, colorStride,
                                                frameCount, generation)
                                            rgb = frameRgb
                                            if (BuildConfig.DEBUG) {
                                                writeDiagnosticRgbOnce(frameRgb, colorWidth, colorHeight, colorStride)
                                            }
                                            imageTime = vinsTimestampMapper.toSystemTimeMilliseconds(
                                                color.timestamp, color.timestampDomain, System.currentTimeMillis().toDouble())
                                            val capturedElapsed = SystemClock.elapsedRealtime() -
                                                max(0L, (System.currentTimeMillis() - imageTime).toLong())
                                            recording = NavigationRecording.capture(NavigationRecording.D455F, capturedElapsed)
                                                .takeIf { imageTime.isFinite() }
                                            NavigationRecording.safe {
                                                NavigationVideoRecorder.offer(recording, frameRgb, colorWidth, colorHeight,
                                                    colorStride, imageTime, color.number.toLong())
                                            }
                                            val imageAge = (System.currentTimeMillis() - imageTime).toLong()
                                            if (imageAge >= -100L && imageAge < 1000L) {
                                                visionHints.offer(
                                                    frameRgb, colorWidth, colorHeight, colorStride,
                                                    SystemClock.elapsedRealtime() - max(0L, imageAge))
                                            }
                                            vinsInput.addImage(imageTime, frameRgb, colorWidth, colorHeight, colorStride, intrinsic, recording)
                                            requestVinsProcessing()
                                        }

                                        // VINS remains independent at 30 Hz. Navigation rendering stays at
                                        // 10 Hz, while an idle semantic worker may consume an additional
                                        // time-aligned RGB/depth frame instead of being capped at 10 Hz.
                                        val navigationFrame = frameCount % NAVIGATION_FRAME_INTERVAL == 0L
                                        val segmenter = semanticSegmenter
                                        val semanticFrame = (!SOURCE_SWINL || navigationFrame) && rgb != null && intrinsic != null &&
                                            imageTime.isFinite() && vinsInitialized &&
                                            frameCount % COLOR_FRAME_INTERVAL == 0L &&
                                            segmenter != null && segmenter.canAcceptFrame()
                                        if ((navigationFrame || semanticFrame) && depthWorker.tryAcquire()) {
                                            val retained = frames.clone()
                                            val frameRgb = rgb
                                            val frameWidth = colorWidth
                                            val frameHeight = colorHeight
                                            val frameStride = colorStride
                                            val frameIntrinsic = intrinsic
                                            val frameTime = imageTime
                                            val frameNumber = frameCount
                                            val frameRecording = recording
                                            try {
                                                depthWorker.execute {
                                                    val owned = retained
                                                    val ownedColor: Frame? = owned.first(StreamType.COLOR)
                                                    try {
                                                        processNavigationFrame(
                                                            owned, ownedColor, frameRgb, frameWidth, frameHeight,
                                                            frameStride, frameIntrinsic, frameTime, frameNumber,
                                                            navigationFrame, semanticFrame, align, verifiedAlign,
                                                            semanticCaptureCount, generation, frameRecording)
                                                    } catch (error: Exception) {
                                                        Log.e(TAG, "Depth stage failed", error)
                                                    } finally {
                                                        ownedColor?.close()
                                                        owned.close()
                                                    }
                                                }
                                            } catch (rejected: RuntimeException) {
                                                retained.close()
                                                throw rejected
                                            }
                                        }
                                    } finally {
                                        colorFrame?.close()
                                        frames.close()
                                    }
                                }
                            } finally {
                                depthWorker.close()
                            }
                        } finally {
                            verifiedAlign.close()
                        }
                    } finally {
                        align.close()
                    }
                } finally {
                    profile.close()
                }
            } finally {
                config.close()
            }
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        } catch (error: Exception) {
            RuntimeRecordingConfiguration.observe("camera_state", NavigationRecording.j("available", false,
                "state", "failed", "reason", error.javaClass.simpleName))
            Log.e(TAG, "RealSense streaming stopped", error)
            if (streaming.get()) {
                runOnUiThread {
                    if (!isDepthCameraCurrent(generation)) return@runOnUiThread
                    listener.onCameraStatus("深度相机启动失败")
                    listener.onFrameStatus(error.message ?: error.javaClass.simpleName)
                }
            }
        } finally {
            RuntimeRecordingConfiguration.observe("camera_state", NavigationRecording.j("available", false,
                "state", "stopped", "reason", "stream_loop_ended"))
            try {
                pipeline.stop()
            } catch (ignored: Exception) {
                // Pipeline may already be stopped after a USB disconnect.
            }
            try {
                pipeline.close()
            } catch (error: Exception) {
                Log.w(TAG, "Unable to close RealSense pipeline", error)
            }
            var queued = videoFrames.poll()
            while (queued != null) {
                queued.close()
                queued = videoFrames.poll()
            }
            vinsInput.clear()
            closeVins()
            var restart: Boolean
            synchronized(this) {
                streaming.set(false)
                if (Thread.currentThread() === streamingThread) {
                    streamingThread = null
                }
                restart = restartStreamingWhenStopped && depthCameraEnabled && (activityResumed || navigationActive)
                restartStreamingWhenStopped = false
            }
            if (restart) runOnUiThread { startStreaming() }
        }
    }

    /** Uses the existing RGB stream before VINS is ready and keeps at most one UI frame queued. */
    private fun updateColorPreview(rgb: ByteArray, width: Int, height: Int, stride: Int,
                                   frame: Long, streamGeneration: Long) {
        if (!isDepthCameraCurrent(streamGeneration) || !activityResumed || frame % PREVIEW_FRAME_INTERVAL != 0L ||
            !colorPreviewPending.compareAndSet(false, true)) return
        val previewGeneration = colorPreviewGeneration
        runOnUiThread {
            try {
                if (!isDepthCameraCurrent(streamGeneration) || !activityResumed ||
                    previewGeneration != colorPreviewGeneration) return@runOnUiThread
                val step = 2
                val pixels = RgbPreviewPixels.convert(rgb, width, height, stride, step)
                val bitmap = Bitmap.createBitmap(
                    pixels,
                    (width + step - 1) / step,
                    (height + step - 1) / step,
                    Bitmap.Config.ARGB_8888)
                listener.onColorPreview(bitmap)
            } finally {
                colorPreviewPending.set(false)
            }
        }
    }

    private fun processNavigationFrame(
        frames: FrameSet,
        colorFrame: Frame?,
        rgb: ByteArray?,
        colorWidth: Int,
        colorHeight: Int,
        colorStride: Int,
        intrinsic: Intrinsic?,
        imageTime: Double,
        frameCount: Long,
        navigationFrame: Boolean,
        semanticFrame: Boolean,
        align: Align,
        verifiedAlign: VerifiedDepthAligner,
        semanticCaptureCount: AtomicLong,
        generation: Long,
        recording: NavigationRecording.CameraSegment?
    ) {
        if (!isDepthCameraCurrent(generation)) return
        val alignStartedNanos = SystemClock.elapsedRealtimeNanos()
        val rawDepthFrame: Frame? = frames.first(StreamType.DEPTH)
        try {
            // MainActivity does not null-check rawDepthFrame here either (line 1000-1001 of the
            // original) — ported as-is rather than "fixed" to stay a faithful 1:1 port.
            val rawDepth = rawDepthFrame!!.`as`<DepthFrame>(Extension.DEPTH_FRAME)
            if (colorFrame == null) return
            val sameClock = rawDepthFrame.timestampDomain == colorFrame.timestampDomain
            val skewMillis = Math.abs(rawDepthFrame.timestamp - colorFrame.timestamp)
            if (!FramePairTiming.valid(sameClock, skewMillis)) {
                NavigationAudit.log(
                    "CAPTURE_REJECT rgb=${colorFrame.number} depth=${rawDepthFrame.number}" +
                        " skew_ms=$skewMillis")
                return
            }
            if (semanticFrame) {
                NavigationAudit.log(
                    "CAPTURE_AUDIT frame=${imageTime / 1000.0} rgb=${colorFrame.number}" +
                        " depth=${rawDepthFrame.number} same_clock=$sameClock skew_ms=$skewMillis")
            }
            val alignedDepth = verifiedAlign.process(frames, rawDepth, colorFrame, align)
            if (!isDepthCameraCurrent(generation)) return
            val alignedNanos = SystemClock.elapsedRealtimeNanos()
            var semanticCopiedNanos = alignedNanos
            if (semanticFrame) {
                val capture = if (NavigationRecording.active(recording)) {
                    val dp = rawDepth.profile
                    val cp = colorFrame.profile
                    try {
                        val di = dp.`as`<com.intel.realsense.librealsense.VideoStreamProfile>(Extension.VIDEO_PROFILE).intrinsic
                        val transform = dp.getExtrinsicTo(cp)
                        InferenceCapture(DepthImage.copy(rawDepth), NavigationRecording.j(
                            "rgb_frame",colorFrame.number,"depth_frame",rawDepthFrame.number,
                            "rgb_raw_ms",colorFrame.timestamp,"depth_raw_ms",rawDepthFrame.timestamp,
                            "rgb_time_domain",colorFrame.timestampDomain.name,"depth_time_domain",rawDepthFrame.timestampDomain.name,
                            "pair_skew_ms",skewMillis,"color_intrinsic",InferenceCapture.intrinsic(intrinsic),
                            "raw_depth_intrinsic",InferenceCapture.intrinsic(di),
                            "depth_to_color_rotation_column_major",NavigationRecording.array(transform.rotation),
                            "depth_to_color_translation_m",NavigationRecording.array(transform.translation),
                            "alignment","librealsense.Align(COLOR)"))
                    } finally { dp.close(); cp.close() }
                } else null
                val semanticDepth = alignedDepth.data
                semanticCopiedNanos = SystemClock.elapsedRealtimeNanos()
                semanticSegmenter?.submitRgb(
                    rgb, colorWidth, colorHeight, colorStride,
                    semanticDepth, alignedDepth.width, alignedDepth.height,
                    alignedDepth.stride, alignedDepth.units, intrinsic,
                    imageTime / 1000.0, capture, recording)
                if (semanticCaptureCount.incrementAndGet() % 10L == 0L) {
                    Log.i(TAG, String.format(
                        Locale.US, "SEMANTIC_CAPTURE align=%.1fms depth_copy=%.1fms frame=%d",
                        (alignedNanos - alignStartedNanos) / 1_000_000.0,
                        (semanticCopiedNanos - alignedNanos) / 1_000_000.0,
                        frameCount))
                }
            }
            if (navigationFrame) {
                val distances = analyzeDepth(alignedDepth)
                if (BuildConfig.DEBUG && activityResumed && frameCount % PREVIEW_FRAME_INTERVAL == 0L) {
                    Log.i("D455fDepth", "frame=$frameCount rgb_frame=${colorFrame.number} " +
                        "camera_ms=$imageTime sectors_m=${distances.left},${distances.center},${distances.right}")
                }
                NavigationRecording.safe { com.elabrador.mobilenavigation.archive.NavigationArchive.event("distance_summary",NavigationRecording.j(
                    "camera_source", "d455f", "rgb_frame",colorFrame.number,"depth_frame",rawDepthFrame.number,"camera_seconds",imageTime/1000.0,
                    "left_m",distances.left,"front_m",distances.center,"right_m",distances.right,
                    "left_valid",distances.left.isFinite(),"front_valid",distances.center.isFinite(),"right_valid",distances.right.isFinite())) }
                val semantic = latestSemanticResult
                updateDepthPreview(alignedDepth, rawDepth, frameCount, generation)
                val shownFrameCount = frameCount
                // The camera thread is faster than the Android UI once the
                // local cost grid is visible. Keep only one UI callback so
                // stale frames cannot accumulate until the Java heap fails.
                if (uiUpdatePending.compareAndSet(false, true)) {
                    runOnUiThread {
                        try {
                            if (isDepthCameraCurrent(generation)) updateUi(distances, shownFrameCount, semantic)
                        } finally {
                            uiUpdatePending.set(false)
                        }
                    }
                }
            }
        } finally {
            rawDepthFrame?.close()
        }
    }

    private fun writeDiagnosticRgbOnce(rgb: ByteArray, width: Int, height: Int, stride: Int) {
        if (diagnosticRgbFrames.incrementAndGet() < 150L) return
        if (!diagnosticRgbWritten.compareAndSet(false, true)) return
        val output = File(context.filesDir, "diagnostic_rgb.ppm")
        try {
            FileOutputStream(output).use { stream ->
                stream.write(String.format(Locale.US, "P6\n%d %d\n255\n", width, height)
                    .toByteArray(StandardCharsets.US_ASCII))
                val rowBytes = width * 3
                for (y in 0 until height) {
                    stream.write(rgb, y * stride, rowBytes)
                }
            }
            Log.i(TAG, "DIAGNOSTIC_RGB path=${output.absolutePath} size=${width}x$height stride=$stride")
        } catch (error: Exception) {
            diagnosticRgbWritten.set(false)
            Log.w(TAG, "Unable to write diagnostic RGB frame", error)
        }
    }

    private fun initializeVins(pipelineProfile: PipelineProfile): Intrinsic {
        var colorProfile: StreamProfile? = null
        var gyroProfile: StreamProfile? = null
        val intrinsic: Intrinsic
        val cameraToImu: Extrinsic
        val device = pipelineProfile.device
        try {
            logCameraInfo(device, CameraInfo.NAME)
            logCameraInfo(device, CameraInfo.FIRMWARE_VERSION)
            logCameraInfo(device, CameraInfo.RECOMMENDED_FIRMWARE_VERSION)
            logCameraInfo(device, CameraInfo.USB_TYPE_DESCRIPTOR)
            logCameraInfo(device, CameraInfo.IMU_TYPE)
            for (sensor in device.querySensors()) {
                var colorSensor = false
                for (activeProfile in sensor.activeStreams) {
                    if (activeProfile.type == StreamType.COLOR) {
                        colorSensor = true
                        break
                    }
                }
                if (colorSensor) configureColorExposure(sensor)
                logSensorOption(sensor, Option.ENABLE_AUTO_EXPOSURE)
                logSensorOption(sensor, Option.EXPOSURE)
                logSensorOption(sensor, Option.GAIN)
                logSensorOption(sensor, Option.AUTO_EXPOSURE_PRIORITY)
                logSensorOption(sensor, Option.AUTO_EXPOSURE_LIMIT)
                logSensorOption(sensor, Option.OPTION_AUTO_EXPOSURE_LIMIT_TOGGLE)
                logSensorOption(sensor, Option.ENABLE_AUTO_WHITE_BALANCE)
                logSensorOption(sensor, Option.WHITE_BALANCE)
                for (profile in sensor.activeStreams) {
                    if (profile.type == StreamType.COLOR) colorProfile = profile
                    if (profile.type == StreamType.GYRO) gyroProfile = profile
                }
            }
            val resolvedColor = colorProfile
            val resolvedGyro = gyroProfile
            if (resolvedColor == null || resolvedGyro == null) {
                throw IllegalStateException("D455F color/gyro profiles unavailable for VINS")
            }
            val videoProfile = resolvedColor.`as`<VideoStreamProfile>(Extension.VIDEO_PROFILE)
            intrinsic = videoProfile.intrinsic
            cameraToImu = resolvedColor.getExtrinsicTo(resolvedGyro)
            observeCameraConfiguration(device, intrinsic, cameraToImu)
        } finally {
            device.close()
        }
        closeVins()
        val vins = VinsMono(intrinsic, cameraToImu)
        vinsMono = vins
        vinsInitialized = false
        latestVinsPoseNanos = 0L
        runOnUiThread { renderVinsStatus(vinsInput.status()) }
        return intrinsic
    }

    private fun logCameraInfo(device: Device, info: CameraInfo) {
        if (device.supportsInfo(info)) {
            Log.i(TAG, "D455F ${info.name}=${device.getInfo(info)}")
        }
    }

    /** Observes read-only SDK state after existing configuration; never changes sensor options. */
    private fun observeCameraConfiguration(device: Device, intrinsic: Intrinsic, cameraToImu: Extrinsic) {
        NavigationRecording.safe {
            val information = JSONObject()
            for (info in arrayOf(CameraInfo.NAME, CameraInfo.FIRMWARE_VERSION,
                CameraInfo.RECOMMENDED_FIRMWARE_VERSION, CameraInfo.USB_TYPE_DESCRIPTOR,
                CameraInfo.PRODUCT_ID, CameraInfo.PRODUCT_LINE, CameraInfo.IMU_TYPE)) {
                information.put(info.name, readConfigurationValue {
                    if (device.supportsInfo(info)) device.getInfo(info) else null
                })
            }
            val sensors = JSONArray()
            for ((sensorIndex, sensor) in device.querySensors().withIndex()) {
                val streams = JSONArray()
                for (profile in sensor.activeStreams) {
                    val stream = NavigationRecording.j("stream_type", profile.type.name,
                        "format", profile.format.name, "index", profile.index,
                        "frame_rate_hz", profile.frameRate, "source", "active librealsense profile")
                    if (profile.`is`(Extension.VIDEO_PROFILE)) {
                        val video = profile.`as`<VideoStreamProfile>(Extension.VIDEO_PROFILE)
                        stream.put("width", video.width).put("height", video.height)
                            .put("intrinsic", readConfigurationValue { InferenceCapture.intrinsic(video.intrinsic) })
                    }
                    streams.put(stream)
                }
                val options = JSONObject()
                for (option in arrayOf(Option.ENABLE_AUTO_EXPOSURE, Option.EXPOSURE, Option.GAIN,
                    Option.AUTO_EXPOSURE_PRIORITY, Option.AUTO_EXPOSURE_LIMIT,
                    Option.OPTION_AUTO_EXPOSURE_LIMIT_TOGGLE, Option.ENABLE_AUTO_WHITE_BALANCE,
                    Option.WHITE_BALANCE)) {
                    options.put(option.name, readConfigurationValue {
                        if (sensor.supports(option)) NavigationRecording.j("value", sensor.getValue(option),
                            "default", sensor.getDefault(option), "minimum", sensor.getMinRange(option),
                            "maximum", sensor.getMaxRange(option), "unit", "librealsense native option units") else null
                    })
                }
                val sensorInfo = NavigationRecording.j("sensor_index", sensorIndex, "active_streams", streams,
                    "options", options, "source", "read-only state after configureColorExposure")
                if (sensor.`is`(Extension.DEPTH_SENSOR)) {
                    sensorInfo.put("depth_unit_m", readConfigurationValue {
                        sensor.`as`<com.intel.realsense.librealsense.DepthSensor>(Extension.DEPTH_SENSOR).depthScale
                    })
                }
                sensors.put(sensorInfo)
            }
            RuntimeRecordingConfiguration.observe("camera", NavigationRecording.j(
                "available", true, "information", information, "librealsense_version", readConfigurationValue { RsContext.getVersion() },
                "sensors", sensors, "color_intrinsic", InferenceCapture.intrinsic(intrinsic),
                "imu_from_color_camera_rotation_column_major", NavigationRecording.array(cameraToImu.rotation),
                "imu_from_color_camera_translation_m", NavigationRecording.array(cameraToImu.translation),
                "extrinsic_source", "active COLOR profile getExtrinsicTo(active GYRO profile)",
                "extrinsic_relation", "p_imu = R_imu_from_color_camera * p_color_camera + t_imu_from_color_camera",
                "alignment_target", "COLOR", "color_coordinates", "optical_x_right_y_down_z_forward_m"))
            RuntimeRecordingConfiguration.observe("camera_state", NavigationRecording.j(
                "available", true, "state", "streaming", "source", "pipeline.start and active profiles"))
        }
    }

    private fun readConfigurationValue(read: () -> Any?): JSONObject = try {
        val value = read()
        if (value == null) NavigationRecording.j("available", false, "reason", "metadata_or_option_not_supported")
        else NavigationRecording.j("available", true, "value", value)
    } catch (error: Exception) {
        NavigationRecording.j("available", false, "reason", error.javaClass.simpleName)
    }

    private fun logSensorOption(sensor: Sensor, option: Option) {
        try {
            if (sensor.supports(option)) {
                Log.i(TAG, String.format(
                    Locale.US, "D455F option %s value=%.3f default=%.3f range=[%.3f,%.3f]",
                    option.name, sensor.getValue(option), sensor.getDefault(option),
                    sensor.getMinRange(option), sensor.getMaxRange(option)))
            }
        } catch (error: Exception) {
            Log.w(TAG, "Unable to query D455F option ${option.name}", error)
        }
    }

    private fun configureColorExposure(sensor: Sensor) {
        try {
            // Preserve RealSense auto exposure/gain, but prevent long indoor
            // exposures from smearing motion beyond the source 21x21 LK window.
            if (sensor.supports(Option.ENABLE_AUTO_EXPOSURE)) {
                sensor.setValue(Option.ENABLE_AUTO_EXPOSURE, 1f)
            }
            if (sensor.supports(Option.AUTO_EXPOSURE_PRIORITY)) {
                sensor.setValue(Option.AUTO_EXPOSURE_PRIORITY, 0f)
            }
            if (sensor.supports(Option.OPTION_AUTO_EXPOSURE_LIMIT_TOGGLE)) {
                sensor.setValue(Option.OPTION_AUTO_EXPOSURE_LIMIT_TOGGLE, 1f)
            }
            if (sensor.supports(Option.AUTO_EXPOSURE_LIMIT)) {
                val limit = max(sensor.getMinRange(Option.AUTO_EXPOSURE_LIMIT),
                    min(COLOR_AUTO_EXPOSURE_LIMIT_US, sensor.getMaxRange(Option.AUTO_EXPOSURE_LIMIT)))
                sensor.setValue(Option.AUTO_EXPOSURE_LIMIT, limit)
                Log.i(TAG, String.format(Locale.US, "D455F color auto-exposure limited to %.0f us", limit))
            } else {
                Log.w(TAG, "D455F color sensor does not support AUTO_EXPOSURE_LIMIT")
            }
        } catch (error: Exception) {
            Log.w(TAG, "Unable to configure D455F color exposure limit", error)
        }
    }

    private fun logColorFrameMetadata(colorFrame: Frame, frameCount: Long) {
        if (frameCount % COLOR_METADATA_LOG_INTERVAL != 0L) return
        try {
            val exposure = if (colorFrame.supportsMetadata(FrameMetadata.ACTUAL_EXPOSURE))
                colorFrame.getMetadata(FrameMetadata.ACTUAL_EXPOSURE) else -1L
            val gain = if (colorFrame.supportsMetadata(FrameMetadata.GAIN_LEVEL))
                colorFrame.getMetadata(FrameMetadata.GAIN_LEVEL) else -1L
            val fps = if (colorFrame.supportsMetadata(FrameMetadata.ACTUAL_FPS))
                colorFrame.getMetadata(FrameMetadata.ACTUAL_FPS) else -1L
            RuntimeRecordingConfiguration.observe("camera_exposure", NavigationRecording.j(
                "available", exposure >= 0L, "source", "actual COLOR FrameMetadata, sampled every $COLOR_METADATA_LOG_INTERVAL frames",
                "frame_number", colorFrame.number, "frame_raw_ms", colorFrame.timestamp,
                "frame_time_domain", colorFrame.timestampDomain.name,
                "exposure_us", if (exposure >= 0L) exposure else null,
                "gain_level", if (gain >= 0L) gain else null,
                "actual_fps_metadata_raw", if (fps >= 0L) fps else null,
                "actual_fps_unit", "unconverted librealsense metadata value",
                "auto_exposure", readConfigurationValue {
                    if (colorFrame.supportsMetadata(FrameMetadata.AUTO_EXPOSURE)) colorFrame.getMetadata(FrameMetadata.AUTO_EXPOSURE) else null
                }, "white_balance", readConfigurationValue {
                    if (colorFrame.supportsMetadata(FrameMetadata.WHITE_BALANCE)) colorFrame.getMetadata(FrameMetadata.WHITE_BALANCE) else null
                }))
            Log.i(TAG, "D455F_COLOR_FRAME exposure_us=$exposure gain=$gain actual_fps=$fps")
        } catch (error: Exception) {
            Log.w(TAG, "Unable to read D455F color frame metadata", error)
        }
    }

    // ---------------------------------------------------------------------
    // VINS
    // ---------------------------------------------------------------------

    private class VinsEstimateWork(val vins: VinsMono, val tracked: VinsMono.TrackedFrame)

    private fun processVinsMeasurements() {
        val local = vinsMono ?: return
        var image = vinsInput.pollReadyImage(local.currentTimeOffsetSeconds())
        while (image != null) {
            val tracked = local.track(image)
            if (local.consumeTrackerRestart()) {
                handleVinsRestart(local, true)
                break
            }
            if (tracked != null) {
                synchronized(vinsEstimateQueueLock) {
                    pendingVinsEstimates.addLast(VinsEstimateWork(local, tracked))
                }
                requestVinsEstimate()
            }
            image = vinsInput.pollReadyImage(local.currentTimeOffsetSeconds())
        }
    }

    private fun requestVinsEstimate() {
        if (vinsEstimatorExecutor.isShutdown || !vinsEstimatePending.compareAndSet(false, true)) return
        vinsEstimatorExecutor.execute {
            try {
                while (true) {
                    val work: VinsEstimateWork? = synchronized(vinsEstimateQueueLock) {
                        pendingVinsEstimates.pollFirst()
                    }
                    if (work == null) break
                    processVinsEstimate(work.vins, work.tracked)
                }
            } finally {
                vinsEstimatePending.set(false)
                synchronized(vinsEstimateQueueLock) {
                    if (pendingVinsEstimates.isNotEmpty()) requestVinsEstimate()
                }
            }
        }
    }

    private fun processVinsEstimate(local: VinsMono, tracked: VinsMono.TrackedFrame) {
        if (vinsMono !== local) return
        val pose = local.process(vinsInput, tracked)
        if (tracked.image.recordingSegment != null) NavigationRecording.safe {
            NavigationRecording.vins(pose, tracked, tracked.generation,
                NavigationRecording.j("time_offset_seconds", local.currentTimeOffsetSeconds()))
        }
        if (pose != null && vinsMono === local) {
            val wasInitialized = vinsInitialized
            if (pose.initialized) {
                consecutiveUninitializedPoses = 0
                vinsInitialized = true
            } else if (wasInitialized) {
                // The estimator can publish a transient non-initialized flag while
                // its sliding-window optimization catches up. Do not destroy the
                // VINS/map state on a single bad output; require a short run of
                // consecutive losses, as the source node does for a real restart.
                consecutiveUninitializedPoses++
            }
            if (wasInitialized && !pose.initialized && consecutiveUninitializedPoses >= 5) {
                consecutiveUninitializedPoses = 0
                vinsInitialized = false
                handleVinsRestart(local, false)
                return
            }
            if (!wasInitialized) vinsInitialized = pose.initialized
            latestVinsPose = pose
            latestVinsPoseNanos = SystemClock.elapsedRealtimeNanos()
            latestPoseCaptureMillis = FrameEvidence(
                pose.timestamp, 0L, System.currentTimeMillis(), SystemClock.elapsedRealtime()
            ).captureElapsedMillis
            calibrationVinsPoseHistory.add(pose)
            semanticSegmenter?.updateVinsPose(pose)
        }
    }

    private fun handleVinsRestart(local: VinsMono, clearInput: Boolean) {
        if (vinsMono !== local) return
        Log.w(TAG, "VINS_RESTART source=" +
            (if (clearInput) "tracker_timestamp_gap" else "estimator_pose_lost") +
            " clearInput=$clearInput")
        if (clearInput) vinsInput.clear()
        vinsResetCount++
        consecutiveUninitializedPoses = 0
        vinsInitialized = false
        latestVinsPose = null
        latestVinsPoseNanos = 0L
        manualRecalibrationRequired = true
        resetVinsDependents()
    }

    private fun resetVinsDependents() {
        latestPlanEvidence = null
        calibrationVinsPoseHistory.clear()
        dynamicHeadingCalibrator.resetForVinsRestart()
        latestSemanticResult = SemanticSegmenter.Result.waiting()
        latestSemanticResultNanos = 0L
        semanticSegmenter?.resetVinsState()
        runOnUiThread {
            if (!depthCameraEnabled) return@runOnUiThread
            resetLocalPlanning()
            if (navigationActive) {
                latestLocalPlan = LocalPlanner.PathResult.waiting("VINS 坐标系已重置，正在重建局部地图")
                planObservation = PlanObservation(latestLocalPlan, null)
                listener.onLocalPlan(latestLocalPlan.toSnapshot())
            }
            renderDynamicHeadingCalibration()
            renderVinsStatus(vinsInput.status())
        }
    }

    private fun requestVinsProcessing() {
        if (vinsExecutor.isShutdown || !vinsDrainPending.compareAndSet(false, true)) return
        vinsExecutor.execute {
            try {
                processVinsMeasurements()
            } finally {
                vinsDrainPending.set(false)
                val local = vinsMono
                if (local != null && vinsInput.hasReadyImage(local.currentTimeOffsetSeconds())) {
                    requestVinsProcessing()
                }
            }
        }
    }

    private fun closeVins() {
        val local = vinsMono
        val hadUsableVinsFrame = vinsInitialized || dynamicHeadingCalibrator.isReady()
        vinsMono = null
        latestVinsPose = null
        vinsInitialized = false
        consecutiveUninitializedPoses = 0
        latestVinsPoseNanos = 0L
        synchronized(vinsEstimateQueueLock) {
            pendingVinsEstimates.clear()
        }
        if (hadUsableVinsFrame) manualRecalibrationRequired = true
        resetVinsDependents()
        local?.close()
    }

    private fun collectVinsImu(frame: Frame) {
        val profile = frame.profile
        try {
            val motion = frame.`as`<MotionFrame>(Extension.MOTION_FRAME)
            val value = motion.motionDataArray
            val domain: TimestampDomain = frame.timestampDomain
            val timestamp = vinsTimestampMapper.toSystemTimeMilliseconds(
                frame.timestamp, domain, System.currentTimeMillis().toDouble())
            val type = profile.type
            val receivedAt = SystemClock.elapsedRealtime()
            NavigationRecording.safe { NavigationRecording.imu(if (type == StreamType.GYRO) 1 else 2, frame.timestamp, domain.name, timestamp, value) }
            if (type == StreamType.GYRO) {
                vinsInput.addGyroscope(timestamp, value[0], value[1], value[2])
                imuWatchdog.onGyro(receivedAt)
            } else if (type == StreamType.ACCEL) {
                vinsInput.addAccelerometer(timestamp, value[0], value[1], value[2])
                imuWatchdog.onAccel(receivedAt)
            }
        } finally {
            profile.close()
        }
    }

    // ---------------------------------------------------------------------
    // Depth preview / distance analysis
    // ---------------------------------------------------------------------

    private fun updateDepthPreview(alignedDepth: DepthImage, nativeDepth: DepthFrame?, frameCount: Long, generation: Long) {
        if (frameCount % PREVIEW_FRAME_INTERVAL != 0L || !previewUpdatePending.compareAndSet(false, true)) {
            return
        }

        try {
            val sourceWidth = alignedDepth.width
            val sourceHeight = alignedDepth.height
            val stride = alignedDepth.stride
            val previewWidth = sourceWidth / PREVIEW_DOWNSAMPLE
            val previewHeight = sourceHeight / PREVIEW_DOWNSAMPLE
            var units = alignedDepth.units
            val pixelCount = previewWidth * previewHeight
            if (previewDepthBuffer == null || previewDepthBuffer!!.size != alignedDepth.dataSize) {
                previewDepthBuffer = ByteArray(alignedDepth.dataSize)
            }
            if (previewPixelBuffer == null || previewPixelBuffer!!.size != pixelCount) {
                previewPixelBuffer = IntArray(pixelCount)
            }
            if (previewBitmap == null || previewBitmap!!.width != previewWidth || previewBitmap!!.height != previewHeight) {
                previewBitmap?.recycle()
                previewBitmap = Bitmap.createBitmap(previewWidth, previewHeight, Bitmap.Config.ARGB_8888)
            }
            var selectedDepth = previewDepthBuffer!!
            val pixels = previewPixelBuffer!!
            alignedDepth.getData(previewDepthBuffer)
            var selectedValid = DepthFrameStats.countValidSamples(
                previewDepthBuffer, sourceWidth, sourceHeight, stride, PREVIEW_DOWNSAMPLE)
            previewUsesNativeDepth = false

            if (nativeDepth != null && nativeDepth.width == sourceWidth &&
                nativeDepth.height == sourceHeight && nativeDepth.stride == stride) {
                if (previewAlternateDepthBuffer == null || previewAlternateDepthBuffer!!.size != nativeDepth.dataSize) {
                    previewAlternateDepthBuffer = ByteArray(nativeDepth.dataSize)
                }
                nativeDepth.getData(previewAlternateDepthBuffer)
                val nativeValid = DepthFrameStats.countValidSamples(
                    previewAlternateDepthBuffer, sourceWidth, sourceHeight, stride, PREVIEW_DOWNSAMPLE)
                if (nativeValid > selectedValid) {
                    selectedDepth = previewAlternateDepthBuffer!!
                    selectedValid = nativeValid
                    units = nativeDepth.units
                    previewUsesNativeDepth = true
                }
            }
            previewValidPercent = if (pixelCount == 0) Float.NaN else selectedValid * 100f / pixelCount

            for (y in 0 until previewHeight) {
                val sourceRow = y * PREVIEW_DOWNSAMPLE * stride
                val outputRow = y * previewWidth
                for (x in 0 until previewWidth) {
                    val sourceIndex = sourceRow + x * PREVIEW_DOWNSAMPLE * 2
                    val rawValue = (selectedDepth[sourceIndex].toInt() and 0xff) or
                        ((selectedDepth[sourceIndex + 1].toInt() and 0xff) shl 8)
                    if (rawValue == 0) {
                        pixels[outputRow + x] = Color.BLACK
                        continue
                    }
                    val meters = rawValue * units
                    var paletteIndex = Math.round(
                        (meters - VALID_MIN_METERS) * 255f / (PREVIEW_MAX_METERS - VALID_MIN_METERS))
                    paletteIndex = max(0, min(255, paletteIndex))
                    pixels[outputRow + x] = DEPTH_PALETTE[paletteIndex]
                }
            }

            previewBitmap!!.setPixels(pixels, 0, previewWidth, 0, 0, previewWidth, previewHeight)
            val bitmap = previewBitmap
            runOnUiThread {
                if (isDepthCameraCurrent(generation)) listener.onDepthPreview(bitmap)
                previewUpdatePending.set(false)
            }
        } catch (error: RuntimeException) {
            previewUpdatePending.set(false)
        }
    }

    private fun analyzeDepth(depth: DepthImage): SectorDistances {
        val width = depth.width
        val height = depth.height
        val yStart = height * 35 / 100
        val yEnd = height * 82 / 100

        val left = sectorDistance(depth, width * 5 / 100, width * 33 / 100, yStart, yEnd)
        val center = sectorDistance(depth, width * 36 / 100, width * 64 / 100, yStart, yEnd)
        val right = sectorDistance(depth, width * 67 / 100, width * 95 / 100, yStart, yEnd)

        return SectorDistances(left, center, right)
    }

    private fun sectorDistance(depth: DepthImage, xStart: Int, xEnd: Int, yStart: Int, yEnd: Int): Float {
        val capacity = max(1,
            ((xEnd - xStart) / SAMPLE_STEP_PIXELS + 1) * ((yEnd - yStart) / SAMPLE_STEP_PIXELS + 1))
        var values = FloatArray(capacity)
        var count = 0

        var y = yStart
        while (y < yEnd) {
            var x = xStart
            while (x < xEnd) {
                val distance = depth.getDistance(x, y)
                if (distance >= VALID_MIN_METERS && distance <= VALID_MAX_METERS) {
                    if (count == values.size) {
                        values = values.copyOf(values.size * 2)
                    }
                    values[count++] = distance
                }
                x += SAMPLE_STEP_PIXELS
            }
            y += SAMPLE_STEP_PIXELS
        }

        if (count < 8) {
            return Float.NaN
        }

        Arrays.sort(values, 0, count)
        val percentileIndex = min(count - 1, Math.round((count - 1) * 0.20f))
        return values[percentileIndex]
    }

    private fun updateUi(distances: SectorDistances, frameCount: Long, semantic: SemanticSegmenter.Result) {
        listener.onDistances(
            formatDistance("左侧", distances.left),
            formatDistance("前方", distances.center),
            formatDistance("右侧", distances.right))

        val frameStatus = StringBuilder(String.format(Locale.CHINA, "深度帧 %,d", frameCount))
        if (previewValidPercent.isFinite()) {
            frameStatus.append(String.format(
                Locale.CHINA, " · 深度有效 %.1f%%（%s）", previewValidPercent,
                if (previewUsesNativeDepth) "原始" else "彩色对齐"))
        }
        val vinsStatus = vinsInput.status()
        NavigationRecording.safe {
            NavigationRecording.resources(vinsStatus,
                NavigationRecording.capture(NavigationRecording.D455F, SystemClock.elapsedRealtime()))
        }
        frameStatus.append(String.format(
            Locale.CHINA,
            " · VINS输入 图像 %,d / 陀螺仪 %,d / 加速度 %,d / 合并IMU %,d / 配对 %,d%s",
            vinsStatus.images, vinsStatus.gyroscope, vinsStatus.accelerometer,
            vinsStatus.unifiedImu, vinsStatus.pairedImages,
            if (vinsStatus.ready()) "（已就绪）" else "（等待数据）"))
        listener.onFrameStatus(frameStatus.toString())
        renderVinsStatus(vinsStatus)
        renderSemanticStatus(semantic)
        renderDirectionGuidance()
    }

    private fun renderDirectionGuidance() {
        if (!depthCameraEnabled) {
            renderGlassesGuidance()
            return
        }
        var guidance: String
        var reason = ""
        val now = SystemClock.elapsedRealtime()
        val published = planObservation
        val cuePlan = published.plan
        val evidence = published.evidence
        val observationFresh = semanticObservationUsable(evidence,now) &&
            semanticSegmenter?.isCurrentEvidence(evidence) == true
        val poseFresh = hasFreshVinsPose(now)
        if (!navigationActive) {
            guidance = ""
        } else if (
            cuePlan.planned && observationFresh && poseFresh && hasNavigationLocation() &&
            dynamicHeadingCalibrator.isReady()
        ) {
            if (cuePlan !== lastCuePlan) {
                lastPlanCue = navigationCueTracker.update(
                    true, cuePlan.success, cuePlan.blocked, cuePlan.steeringDegrees)
                lastCuePlan = cuePlan
            }
            guidance = lastPlanCue
            cueEvidence = evidence
            if (guidance == "停止") {
                reason = if (cuePlan.blocked) "纯跟踪前方受阻" else "A* 未找到安全路径"
            }
        } else {
            reason = when {
                !poseFresh -> "等待新鲜 VINS 位姿"
                !observationFresh -> semanticSegmenter?.modelPreparationStatus() ?: "等待新鲜语义地图"
                !hasNavigationLocation() -> "等待手机定位"
                !dynamicHeadingCalibrator.isReady() -> "等待地理方向对齐"
                else -> cuePlan.waitingReason.orEmpty()
            }
            guidance = if (!poseFresh || !semanticObservationUsable(cueEvidence,now)) "停止" else ""
        }

        guidance = guidanceStabilizer.updateValidated(
            guidance, navigationActive, now, cueEvidence,
            if (SOURCE_SWINL) SemanticObservationPolicy.SWIN_MAP_MAX_MILLIS else FrameEvidence.MAX_AGE_MILLIS)
        if (!navigationActive) cueEvidence = null
        val auditNow = SystemClock.elapsedRealtimeNanos()
        if (navigationActive &&
            (guidance != lastAuditCue || reason != lastAuditReason ||
                auditNow - lastAuditNanos > TimeUnit.SECONDS.toNanos(1))
        ) {
            NavigationRecording.safe { com.elabrador.mobilenavigation.archive.NavigationArchive.event("navigation_cue", NavigationRecording.j(
                "cue", guidance, "reason", reason, "raw_cue", lastPlanCue, "evidence", NavigationRecording.evidence(evidence),
                "observation_fresh", observationFresh, "pose_fresh", poseFresh)) }
            lastAuditCue = guidance
            lastAuditReason = reason
            lastAuditNanos = auditNow
            NavigationAudit.log(
                "CUE_AUDIT cue=$guidance reason=$reason frame=" +
                    (evidence?.cameraSeconds ?: "none") +
                    " frame_age_ms=" + (evidence?.ageMillis(now) ?: -1L) +
                    " raw=$lastPlanCue")
        }
        if (navigationActive && reason.isEmpty() && guidance == "停止" && lastPlanCue != "停止") {
            reason = "安全路径恢复确认中（1.5秒）"
        }
        if (navigationActive && reason.isNotEmpty()) {
            listener.onLocalPlanMetrics(
                localPlanMetricsText() + "\n" + (if (guidance == "停止") "安全停止：" else "等待：") + reason,
                if (guidance == "停止") GuidanceLevel.DANGER else GuidanceLevel.WARNING)
        }
        val level = when {
            guidance == "停止" -> GuidanceLevel.DANGER
            guidance == "直走" -> GuidanceLevel.SAFE
            guidance.isEmpty() -> GuidanceLevel.MUTED
            else -> GuidanceLevel.WARNING
        }
        val speechText = guidanceTextComposer.update(guidance, visionHintSnapshot, now)
        listener.onGuidanceChanged(speechText, level)
    }

    private fun renderGlassesGuidance() {
        val now = SystemClock.elapsedRealtime()
        if (navigationActive) {
            if (!showingGlassesHeldMap) {
                glassesGuidance.retainedMap(now)?.let {
                    showingGlassesHeldMap = true
                    listener.onLocalPlan(it.toSnapshot())
                }
            }
            val cue = glassesGuidance.update(now, glassesRouteBearing, glassesHeadingAlignmentRequired)
            publishGlassesSpeech(cue.text, cue.level, cue.stopDepth ?: glassesGuidance.observation,
                phoneDepthStop = cue.stopDepth != null)
        } else {
            val cue = if (activityResumed && glassesObstaclePreviewEnabled) glassesGuidance.previewCue(now)
                else GlassesObstacleGuidance.Cue.NONE
            publishGlassesSpeech(cue.text, cue.level, glassesGuidance.observation)
        }
    }

    private fun publishGlassesSpeech(
        text: String, level: GuidanceLevel, observation: GlassesObstacleGuidance.Observation?,
        phoneDepthStop: Boolean = false
    ) {
        if (text != lastGlassesSpeech) {
            lastGlassesSpeech = text
            if (text.isNotEmpty()) {
                val now = SystemClock.elapsedRealtime()
                val reason = GlassesObstacleGuidance.unavailableReason(observation, now)
                Log.i("GlassesObstacle", "cue=$text preview=${!navigationActive}" +
                    " sample_elapsed_ms=${observation?.capturedAt}" +
                    " front_m=${observation?.front} depth_age_ms=${observation?.let { now - it.capturedAt }}" +
                    " depth_unavailable=$reason depth_in_current_view=${observation != null && glassesGuidance.depthInCurrentView()}")
            }
            if (navigationActive) NavigationRecording.safe {
                com.elabrador.mobilenavigation.archive.NavigationArchive.event("navigation_cue", NavigationRecording.j(
                    "camera_source", if (phoneCameraActive) "phone" else "glasses", "spoken_text", text,
                    "sample_elapsed_ms", observation?.capturedAt,
                    "trigger", if (phoneDepthStop) "phone_front_depth" else null,
                    "front_m", if (phoneDepthStop) observation?.front else null,
                    "depth_age_ms", if (phoneDepthStop && observation != null)
                        SystemClock.elapsedRealtime() - observation.capturedAt else null))
            }
        }
        listener.onGuidanceChanged(text, level)
    }

    private fun computeLocalPlan(semantic: SemanticSegmenter.Result,
                                 requireFresh: Boolean = true): LocalPlanner.PathResult {
        val evidence = semantic.evidence
        if (evidence == null || (requireFresh && !semanticObservationUsable(evidence,SystemClock.elapsedRealtime()))) {
            return LocalPlanner.PathResult.waiting("语义观测过期")
        }
        val plan=computeLocalPlan(semantic.localCostGrid, semantic.mapPose, evidence,semantic.displayCostGrid)
        // A missing GPS/route/heading can block planning without hiding a
        // genuinely completed semantic map. This remains an unplanned result.
        return if(SOURCE_SWINL && plan.visualizationGrid==null && semantic.displayCostGrid!=null)
            LocalPlanner.PathResult.waitingWithGrid(plan.waitingReason,
                Array(MapTransform.HEIGHT) { row -> semantic.displayCostGrid.copyOfRange(
                    row*MapTransform.WIDTH,(row+1)*MapTransform.WIDTH) }) else plan
    }

    private fun computeLocalPlan(costGrid: IntArray?, mapPose: VinsMono.Pose?,
                                 evidence: FrameEvidence, displayGrid: IntArray? = null): LocalPlanner.PathResult {
        if (!navigationActive) return LocalPlanner.PathResult.waitingForTarget()
        if (!hasNavigationLocation()) return LocalPlanner.PathResult.waiting("等待手机定位")
        if (!routeFollower.hasRoute()) return LocalPlanner.PathResult.waiting("等待全局路线")
        if (costGrid == null || costGrid.size != MapTransform.WIDTH * MapTransform.HEIGHT) {
            return LocalPlanner.PathResult.waiting("等待语义点云/OctoMap局部代价图")
        }
        val grid = Array(MapTransform.HEIGHT) { IntArray(MapTransform.WIDTH) }
        for (row in 0 until MapTransform.HEIGHT) {
            System.arraycopy(costGrid, row * MapTransform.WIDTH, grid[row], 0, MapTransform.WIDTH)
        }
        val location = lastLocation ?: return LocalPlanner.PathResult.waiting("等待手机定位")
        val guidance = routeFollower.update(
            location.latitude,
            location.longitude,
            if (location.hasAccuracy()) location.accuracy else Float.NaN,
            Float.NaN,
            location.elapsedRealtimeNanos
        ) ?: return LocalPlanner.PathResult.waiting(routeFollower.waitingReason())
        if (mapPose == null || !mapPose.initialized) {
            return LocalPlanner.PathResult.waiting("等待与地图同步的 VINS 位姿")
        }
        if (!dynamicHeadingCalibrator.isReady()) {
            return LocalPlanner.PathResult.waiting("等待地理方向对齐")
        }
        val relativeTarget =
            dynamicHeadingCalibrator.relativeTargetDegrees(guidance.targetBearingDegrees, mapPose)
        if (!relativeTarget.isFinite()) return LocalPlanner.PathResult.waiting("等待有效 VINS 位姿")
        val radians = Math.toRadians(relativeTarget.toDouble())
        val targetRow = cos(radians).toFloat()
        val targetCol = sin(radians).toFloat()
        NavigationAudit.log(
            "TARGET_AUDIT frame=${evidence.cameraSeconds} pose=${mapPose.timestamp}" +
                " gps_ns=${location.elapsedRealtimeNanos} gps_to_frame_ms=" +
                (evidence.captureElapsedMillis - location.elapsedRealtimeNanos / 1_000_000L) +
                " geo=${guidance.targetBearingDegrees} camera_relative=$relativeTarget" +
                " pose_xy=${mapPose.x},${mapPose.y} map_yaw=${mapPose.egoRightAxisYawRadians()}" +
                " cross_track=${guidance.crossTrackMeters}" +
                " calibration=${dynamicHeadingCalibrator.status()}")
        AStar.resetTiming()
        val result = localPlanner.plan(
            grid, MapTransform.RESOLUTION, -7.9f, -7.9f,
            0f, 0f, targetCol, targetRow, mapPose,
            if(SOURCE_SWINL && displayGrid!=null) Array(MapTransform.HEIGHT) { row ->
                displayGrid.copyOfRange(row*MapTransform.WIDTH,(row+1)*MapTransform.WIDTH)
            } else null)
        val timing = AStar.timing()
        NavigationAudit.log("ASTAR_AUDIT generation=${evidence.generation} frame=${evidence.cameraSeconds}" +
            " searches=${timing.searches} search_ms=${timing.nanos / 1e6}" +
            " success=${result.success}")
        return result
    }

    /**
     * Render the latest semantic cost grid for diagnosis even when its camera
     * evidence has aged out.  This path is visualization-only: the published
     * plan observation retains its old evidence, so the safety gate keeps
     * guidance stopped until a fresh map arrives.
     */
    private fun staleCostGridForDisplay(semantic: SemanticSegmenter.Result): LocalPlanner.PathResult? {
        val costGrid = (if(SOURCE_SWINL) semantic.displayCostGrid else semantic.localCostGrid) ?: return null
        if (costGrid.size != MapTransform.WIDTH * MapTransform.HEIGHT) return null
        val grid = Array(MapTransform.HEIGHT) { row ->
            IntArray(MapTransform.WIDTH).also { dst ->
                System.arraycopy(costGrid, row * MapTransform.WIDTH, dst, 0, MapTransform.WIDTH)
            }
        }
        return LocalPlanner.PathResult.waitingWithGrid(
            "语义地图已过期（仅显示，安全停止）", grid)
    }

    private fun requestLocalPlanRefresh() {
        requestLocalPlanRefresh(null)
    }

    private fun requestLocalPlanRefresh(newMap: SemanticSegmenter.Result?) {
        val segmenter = semanticSegmenter
        if (!depthCameraEnabled || !navigationActive || segmenter == null) {
            return
        }
        if (newMap != null) pendingLocalPlanMap.set(newMap)
        // Keep one pending refresh while A* is running. A newly completed semantic map
        // must replace the consumed request instead of being dropped until another map arrives.
        localPlanRefreshRequested.set(true)
        if (!localPlanPending.compareAndSet(false, true)) return
        localPlanExecutor.execute {
            try {
                while (navigationActive && localPlanRefreshRequested.getAndSet(false)) {
                    refreshLocalPlanOnce(segmenter)
                }
            } catch (error: Exception) {
                Log.e(TAG, "Local map reprojection/A* refresh failed", error)
            } finally {
                localPlanPending.set(false)
                // Close the race where a result arrives after the drain loop observes false
                // but before localPlanPending is cleared.
                if (navigationActive && localPlanRefreshRequested.get()) {
                    requestLocalPlanRefresh()
                }
            }
        }
    }

    private fun refreshLocalPlanOnce(segmenter: SemanticSegmenter) {
        val generation = localPlanGeneration.get()
        val refreshStartedNanos = SystemClock.elapsedRealtimeNanos()
        val requestedMap = pendingLocalPlanMap.getAndSet(null)
        val projected = requestedMap ?: if (SOURCE_SWINL) return else segmenter.reprojectLatestLocalMap()
        if (generation != localPlanGeneration.get()) return
        if (projected == null) {
            val waiting = LocalPlanner.PathResult.waiting(segmenter.localMapWaitingReason())
            val sequence = localPlanSequence.incrementAndGet()
            planObservation = PlanObservation(waiting, latestPlanEvidence)
            latestLocalPlan = waiting
            recordLocalPlanMetrics(refreshStartedNanos, -1L)
            runOnUiThread {
                if (generation != localPlanGeneration.get() ||
                    sequence < latestRenderedLocalPlanSequence
                ) return@runOnUiThread
                latestRenderedLocalPlanSequence = sequence
                renderSemanticStatus(latestSemanticResult)
                renderLocalPlanMetrics()
                if (!hasValidLocalPlanDisplay) listener.onLocalPlan(waiting.toSnapshot())
            }
            return
        }
        val evidence = projected.evidence ?: return
        if (!semanticObservationUsable(evidence,SystemClock.elapsedRealtime())) {
            // Run A* for visualization/timing only. Its acquisition evidence is
            // retained below and remains expired for all movement guidance.
            val diagnosticStarted = SystemClock.elapsedRealtimeNanos()
            val diagnosticPlan = computeLocalPlan(projected, requireFresh = false)
            val diagnosticDuration = SystemClock.elapsedRealtimeNanos() - diagnosticStarted
            NavigationRecording.safe { NavigationRecording.plan(diagnosticPlan,evidence,diagnosticDuration,false) }
            val status = "语义地图已过期（仅显示，安全停止）"
            val display = if (diagnosticPlan.visualizationGrid != null)
                diagnosticPlan.withDisplayStatus(status) else staleCostGridForDisplay(projected)
            if (display == null || generation != localPlanGeneration.get()) return
            val sequence = localPlanSequence.incrementAndGet()
            latestSemanticResult = projected
            latestLocalPlan = display
            latestPlanEvidence = evidence
            planObservation = PlanObservation(diagnosticPlan, evidence)
            recordLocalPlanMetrics(refreshStartedNanos, diagnosticDuration)
            runOnUiThread {
                if (generation != localPlanGeneration.get() ||
                    sequence < latestRenderedLocalPlanSequence
                ) return@runOnUiThread
                latestRenderedLocalPlanSequence = sequence
                renderSemanticStatus(projected)
                renderLocalPlanMetrics()
                listener.onLocalPlan(display.toSnapshot(evidence))
                hasValidLocalPlanDisplay = true
                renderDirectionGuidance()
            }
            NavigationAudit.log(
                "PLAN_DISPLAY_STALE frame=${evidence.cameraSeconds}" +
                    " age_ms=${evidence.ageMillis(SystemClock.elapsedRealtime())}" +
                    " astar_ms=${diagnosticDuration / 1e6}" +
                    " planned=${diagnosticPlan.planned} success=${diagnosticPlan.success}" +
                    " movement_authorized=false")
            return
        }
        val planStartedNanos = SystemClock.elapsedRealtimeNanos()
        val plan = computeLocalPlan(projected)
        if (generation != localPlanGeneration.get()) return
        val planDurationNanos = SystemClock.elapsedRealtimeNanos() - planStartedNanos
        NavigationRecording.safe { NavigationRecording.plan(plan,evidence,planDurationNanos,semanticObservationUsable(evidence,SystemClock.elapsedRealtime())) }
        if (!semanticObservationUsable(evidence,SystemClock.elapsedRealtime())) return
        val sequence = localPlanSequence.incrementAndGet()
        latestSemanticResult = projected
        planObservation = PlanObservation(plan, evidence)
        latestPlanEvidence = evidence
        latestLocalPlan = plan
        recordLocalPlanMetrics(refreshStartedNanos, planDurationNanos)
        if (sequence % 30L == 0L) {
            Log.i(
                TAG,
                String.format(
                    Locale.US,
                    "Local plan #%d: known=%d path=%d steering=%.1f blocked=%s",
                    sequence,
                    projected.costGridKnownCount,
                    plan.worldPath.size,
                    plan.steeringDegrees,
                    plan.blocked))
        }
        runOnUiThread {
            if (generation != localPlanGeneration.get() ||
                sequence != localPlanSequence.get() ||
                !semanticObservationUsable(evidence,SystemClock.elapsedRealtime())
            ) return@runOnUiThread
            latestRenderedLocalPlanSequence = sequence
            renderSemanticStatus(projected)
            renderLocalPlanMetrics()
            listener.onLocalPlan(plan.toSnapshot(evidence))
            hasValidLocalPlanDisplay = true
            updateNavigationGuidance()
            renderDirectionGuidance()
            NavigationAudit.log(
                "PLAN_AUDIT generation=${evidence.generation} frame=${evidence.cameraSeconds}" +
                    " plan_ms=${planDurationNanos / 1e6}" +
                    " ui_queue_ms=" +
                    ((SystemClock.elapsedRealtimeNanos() - planStartedNanos - planDurationNanos) / 1e6) +
                    " map_to_plan_ms=${(planStartedNanos - refreshStartedNanos) / 1e6}" +
                    " capture_to_display_ms=${evidence.ageMillis(SystemClock.elapsedRealtime())}" +
                    " planned=${plan.planned} success=${plan.success} blocked=${plan.blocked}")
        }
    }

    private fun recordLocalPlanMetrics(refreshStartedNanos: Long, planDurationNanos: Long) {
        latestLocalPlanDurationNanos = planDurationNanos
        val evidence = latestPlanEvidence
        val semanticNanos =
            if (evidence == null) 0L else evidence.captureElapsedMillis * 1_000_000L
        latestLocalPlanInputAgeNanos =
            if (semanticNanos > 0L) max(0L, refreshStartedNanos - semanticNanos) else -1L
    }

    fun onLocalMapDrawn(cameraSeconds: Double, captureMillis: Long, generation: Long, drawnMillis: Long) {
        if (!navigationActive || !cameraSeconds.isFinite() || captureMillis < 0) return
        if (phoneCameraActive) {
            val evidence = phoneMapDrawEvidence?.takeIf {
                generation == glassesGeneration && generation == it.generation &&
                    cameraSeconds == it.cameraSeconds && captureMillis == it.captureElapsedMillis
            } ?: return
            NavigationRecording.cameraEvent(evidence.recordingSegment, "local_map_drawn", NavigationRecording.j(
                "evidence", NavigationRecording.evidence(evidence), "drawn_elapsed_ms", drawnMillis,
                "capture_to_draw_ms", drawnMillis - captureMillis, "usable_route", phoneMapDrawHasRoute))
            return
        }
        if (generation != latestPlanEvidence?.generation) return
        val evidence = latestPlanEvidence?.takeIf { it.cameraSeconds == cameraSeconds &&
            it.generation == generation && it.captureElapsedMillis == captureMillis }
            ?: FrameEvidence(cameraSeconds, generation, captureMillis)
        if (!renderedObservations.observeDrawn(evidence, drawnMillis)) return
        NavigationRecording.cameraEvent(evidence.recordingSegment, "local_map_drawn", NavigationRecording.j(
            "evidence", NavigationRecording.evidence(evidence), "drawn_elapsed_ms", drawnMillis,
            "capture_to_draw_ms", drawnMillis - captureMillis))
        latestLocalPlanCompletedNanos = drawnMillis * 1_000_000L
        latestLocalPlanRefreshNanos =
            renderedObservations.intervalMillis.let { if (it < 0) -1L else it * 1_000_000L }
    }

    private fun renderSemanticStatus(semantic: SemanticSegmenter.Result) {
        if (semantic.inferenceMillis <= 0L) {
            return
        }
        if (SOURCE_SWINL) {
            listener.onSemanticOverlay(String.format(Locale.CHINA,
                "Swin-L 语义：%s · NPU推理 %.2f 秒 · 采集距今 %s\n地图仅随新的 Swin-L 语义结果更新",
                semantic.label, semantic.inferenceMillis / 1000f,
                captureAgeText(semantic.evidence, SystemClock.elapsedRealtime())), GuidanceLevel.MUTED)
            return
        }
        if (!semantic.centerCost.isFinite()) {
            val text = if (semantic.semanticPointCount > 0 && semantic.octomapLeafCount > 0) {
                String.format(
                    Locale.CHINA,
                    "%s：中心类别 %s · 语义点云 %,d 点 · OctoMap %,d 叶节点 · 局部代价栅格 %,d/6400 格 · %s · %s · 推理 %.1f 秒",
                    BuildConfig.SEMANTIC_MODEL_NAME, semantic.label, semantic.semanticPointCount,
                    semantic.octomapLeafCount, semantic.costGridKnownCount,
                    if (semantic.groundHeight.isFinite())
                        String.format(Locale.CHINA, "地面修正 %,d 格", semantic.groundClearedCells)
                    else "未检出可靠地面",
                    semantic.backend, semantic.inferenceMillis / 1000f)
            } else {
                String.format(
                    Locale.CHINA,
                    "%s语义分割正常，中心类别 %s · %s · 推理 %.1f 秒；等待语义点云/OctoMap数据",
                    BuildConfig.SEMANTIC_MODEL_NAME, semantic.label, semantic.backend, semantic.inferenceMillis / 1000f)
            }
            listener.onSemanticOverlay(text, GuidanceLevel.MUTED)
            return
        }
        if (semantic.isNotWalkable) {
            val reason = if (semantic.obstacleDistance.isFinite())
                String.format(Locale.CHINA, "深度距离 %.1f 米", semantic.obstacleDistance)
            else "局部代价超过 50"
            val text = String.format(
                Locale.CHINA, "%s：前方%s，类别 %s · 左 %.0f / 前 %.0f / 右 %.0f · %s · 推理 %.1f 秒",
                BuildConfig.SEMANTIC_MODEL_NAME, reason, semantic.label, semantic.leftCost * 100f,
                semantic.centerCost * 100f, semantic.rightCost * 100f, semantic.backend, semantic.inferenceMillis / 1000f)
            listener.onSemanticOverlay(text, GuidanceLevel.WARNING)
        } else {
            val text = String.format(
                Locale.CHINA,
                "%s局部代价：左 %.0f / 前 %.0f / 右 %.0f，前方无不可通行栅格 · %s · 推理 %.1f 秒",
                BuildConfig.SEMANTIC_MODEL_NAME, semantic.leftCost * 100f, semantic.centerCost * 100f,
                semantic.rightCost * 100f, semantic.backend, semantic.inferenceMillis / 1000f)
            listener.onSemanticOverlay(text, GuidanceLevel.MUTED)
        }
    }

    private fun renderVinsStatus(status: VinsInputBuffer.Status) {
        val pose = latestVinsPose
        val text: String
        val level: GuidanceLevel
        if (vinsMono == null) {
            text = "VINS：等待深度相机\n尚未启动图像和 IMU 处理"
            level = GuidanceLevel.MUTED
        } else if (pose != null && pose.initialized && !hasFreshVinsPose(SystemClock.elapsedRealtime())) {
            text = "VINS：位姿更新中断\n等待新的图像与 IMU 同步结果"
            level = GuidanceLevel.WARNING
        } else if (pose != null && pose.initialized) {
            val ageSeconds = if (latestVinsPoseNanos > 0L)
                (SystemClock.elapsedRealtimeNanos() - latestVinsPoseNanos) / 1_000_000_000f
            else 0f
            text = String.format(
                Locale.CHINA, "VINS：初始化成功\n位姿年龄 %.1f 秒 · 已配对 %,d 帧%s",
                max(0f, ageSeconds), status.pairedImages,
                if (status.droppedImages > 0) String.format(Locale.CHINA, " · 输入丢弃 %,d", status.droppedImages) else "")
            level = GuidanceLevel.SAFE
        } else if (status.ready()) {
            text = if (vinsResetCount > 0)
                String.format(Locale.CHINA, "VINS：已重置 %d 次，重新初始化中\n图像和 IMU 已同步，请缓慢平移并转动", vinsResetCount)
            else "VINS：初始化中\n图像和 IMU 已同步，请缓慢平移并转动"
            level = GuidanceLevel.WARNING
        } else {
            text = String.format(Locale.CHINA, "VINS：等待同步输入\n图像 %,d · 合并 IMU %,d", status.images, status.unifiedImu)
            level = GuidanceLevel.MUTED
        }
        listener.onVinsStatus(text, level)
    }

    private fun renderLocalPlanMetrics() {
        if (!navigationActive) {
            listener.onLocalPlanMetrics("A*诊断：等待开始导航", GuidanceLevel.MUTED)
            return
        }
        listener.onLocalPlanMetrics(localPlanMetricsText(),
            if (semanticObservationUsable(latestPlanEvidence,SystemClock.elapsedRealtime())) GuidanceLevel.SAFE else GuidanceLevel.WARNING)
    }

    private fun localPlanMetricsText(): String {
        val now = SystemClock.elapsedRealtime()
        val duration = if (latestLocalPlanDurationNanos >= 0L)
            String.format(Locale.CHINA, "%.1f ms", latestLocalPlanDurationNanos / 1_000_000f) else "--"
        val refresh = if (latestLocalPlanRefreshNanos >= 0L)
            String.format(Locale.CHINA, "%.0f ms", latestLocalPlanRefreshNanos / 1_000_000f) else "--"
        val semanticAge = captureAgeText(latestPlanEvidence, now)
        val silence = renderedObservations.silentMillis(now).let {
            if (it >= 0) String.format(Locale.CHINA, "%.1f 秒", it / 1000f) else "--" }
        val timing=semanticSegmenter?.latestInference()
        val model=timing?.let { String.format(Locale.CHINA,"%.3f 秒",it.modelMillis()/1000) } ?: "等待首帧"
        val pipeline=timing?.takeIf { it.mapNanos > 0 }?.let {
            String.format(Locale.CHINA,"%.3f 秒",it.pipelineMillis()/1000)
        } ?: if (hasFreshVinsPose(now)) "等待建图" else "等待 VINS 位姿"
        val displayedAge=renderedObservations.captureToDrawMillis().let {
            if(it>=0)String.format(Locale.CHINA,"%.3f 秒",it/1000.0) else "等待首图" }
        return String.format(Locale.CHINA,
            "Swin-L NPU单帧推理 %s · 预处理至建图 %s\n语义地图：上次间隔 %s · 近5秒 %.1f Hz\n本图采集→显示 %s · 当前采集帧龄 %s\n距上次新图 %s · 局部规划 %s（含路径复用）",
            model, pipeline, refresh, renderedObservations.recentHz(now), displayedAge, semanticAge, silence, duration)
    }

    private fun semanticObservationUsable(evidence: FrameEvidence?,now: Long): Boolean =
        if (SOURCE_SWINL) SemanticObservationPolicy.usable(evidence,now) else evidence?.fresh(now)==true

    private fun hasFreshVinsPose(now: Long): Boolean {
        val capturedAt = latestPoseCaptureMillis
        return latestVinsPose?.initialized == true && capturedAt >= 0L &&
            now - capturedAt in 0L until FrameEvidence.MAX_AGE_MILLIS
    }

    private fun captureAgeText(evidence: FrameEvidence?, now: Long): String {
        val age = evidence?.ageMillis(now) ?: return "--"
        return if (age >= 0 && age != Long.MAX_VALUE)
            String.format(Locale.CHINA, "%.1f 秒", age / 1000.0) else "--"
    }

    private fun resetLocalPlanning(automaticReroute: Boolean = false) {
        val keepPhoneDepthStop = phoneCameraActive && navigationActive
        val retainStream = automaticReroute && keepPhoneDepthStop && !depthCameraEnabled
        val retainedView = if (retainStream) {
            glassesRouteRevision++
            glassesRouteBearing = Float.NaN
            glassesRouteBearingAt = -1L
            glassesGuidance.currentView?.takeIf {
                it.phoneCamera && it.navigationActive && it.evidence.generation == glassesGeneration
            }?.awaitingPhoneRoute(glassesRouteRevision)
        } else {
            glassesGeneration++
            glassesRouteRevision = 0L
            null
        }
        showingGlassesHeldMap = false
        phoneMapDrawEvidence = null
        phoneMapDrawHasRoute = false
        semanticSegmenter?.updateGlassesView(retainedView, glassesPlanListener)
        glassesGuidance.reset(keepPhoneDepthStop)
        if (retainedView != null) glassesGuidance.observeView(retainedView)
        if (!keepPhoneDepthStop) lastGlassesSpeech = ""
        if (!navigationActive) {
            glassesRouteBearing = Float.NaN
            glassesRouteBearingAt = -1L
            if (phoneCameraActive) {
                glassesHeadingReference = null
                glassesPoseGeneration = null
                glassesHeadingAlignmentRequired = false
                resetPhoneHeadingCandidate()
            }
            if (!depthCameraEnabled) renderGlassesHeadingCalibration()
        }
        localPlanGeneration.incrementAndGet()
        localPlanRefreshRequested.set(false)
        pendingLocalPlanMap.set(null)
        localPlanner.clearTargetPath()
        latestLocalPlan = if (SOURCE_SWINL && navigationActive && routeFollower.hasRoute()) {
            waitingForFirstMap()
        } else LocalPlanner.PathResult.waitingForTarget()
        planObservation = PlanObservation(latestLocalPlan, null)
        latestPlanEvidence = null
        cueEvidence = null
        latestRenderedLocalPlanSequence = 0L
        latestLocalPlanDurationNanos = -1L
        latestLocalPlanRefreshNanos = -1L
        latestLocalPlanCompletedNanos = 0L
        latestLocalPlanInputAgeNanos = -1L
        hasValidLocalPlanDisplay = false
        renderedObservations.reset()
        navigationCueTracker.reset()
        lastCuePlan = null
        lastPlanCue = ""
        listener.onLocalPlan(latestLocalPlan.toSnapshot())
        renderLocalPlanMetrics()
    }

    private fun waitingForFirstMap(): LocalPlanner.PathResult = LocalPlanner.PathResult.waiting(
        semanticSegmenter?.modelPreparationStatus() ?: "正在生成首张局部地图")

    private fun formatDistance(label: String, distance: Float): String {
        if (!distance.isFinite()) {
            return "$label\n-- m"
        }
        return String.format(Locale.CHINA, "%s\n%.2f m", label, distance)
    }

    private fun isCloserThan(distance: Float, threshold: Float): Boolean =
        distance.isFinite() && distance < threshold

    private fun clearance(distance: Float): Float =
        if (distance.isFinite()) distance else VALID_MAX_METERS

    private fun LocalPlanner.PathResult.toSnapshot(
        evidence: FrameEvidence? = null
    ): LocalPlanSnapshot = LocalPlanSnapshot(
        worldPath, planned, success, steeringDegrees, blocked,
        startCost, targetCost, obstacleCount, visualizationGrid, waitingReason,
        evidence?.cameraSeconds, evidence?.captureElapsedMillis ?: -1L,
        evidence?.generation ?: -1L)

    private class SectorDistances(val left: Float, val center: Float, val right: Float)
}
