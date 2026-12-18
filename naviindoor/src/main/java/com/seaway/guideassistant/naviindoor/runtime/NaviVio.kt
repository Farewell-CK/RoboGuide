package com.seaway.guideassistant.naviindoor.runtime

import android.content.Context
import android.hardware.*
import android.hardware.camera2.CameraCharacteristics as CC
import android.hardware.camera2.CaptureRequest
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import androidx.camera.camera2.interop.Camera2CameraInfo
import androidx.camera.camera2.interop.Camera2Interop
import androidx.camera.camera2.interop.ExperimentalCamera2Interop
import androidx.camera.core.CameraInfo
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import com.elabrador.mobilenavigation.PhoneVisualInertialTracker
import com.seaway.guideassistant.naviindoor.core.*
import java.util.UUID

/** One rear-camera stream and raw phone IMU, entirely on-device; independent of depth inference. */
@androidx.annotation.OptIn(ExperimentalCamera2Interop::class)
class NaviVio(context: Context) : AutoCloseable {
    private val sensors = context.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val lock = Any()
    @Volatile private var engine: PhoneVisualInertialTracker? = null
    @Volatile private var enabled = false
    @Volatile private var realtime = false
    @Volatile private var failed = false
    @Volatile private var lastImageAt = -1L
    @Volatile private var lastAccelAt = -1L
    @Volatile private var lastGyroAt = -1L
    private var info: Camera2CameraInfo? = null
    private var thread: HandlerThread? = null
    private var listener: SensorEventListener? = null
    private var raster: VioCameraGeometry? = null
    private var geometryKey = ""
    private var sessionId = ""
    private var undistort = false
    @Volatile var diagnosticReason = "initializing"; private set

    /** Configure the stream before bindToLifecycle so sensor and optical parameters agree. */
    fun prepare(builder: ImageAnalysis.Builder, cameraInfo: CameraInfo) = synchronized(lock) {
        close()
        try {
            val camera = Camera2CameraInfo.from(cameraInfo)
            info = camera
            realtime = camera.getCameraCharacteristic(CC.SENSOR_INFO_TIMESTAMP_SOURCE) == CC.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME
            if (!realtime) { diagnosticReason = "camera_timestamp_not_realtime"; return@synchronized }
            val accel = sensors.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
            val gyro = sensors.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
            if (accel == null || gyro == null) { diagnosticReason = "missing_imu"; return@synchronized }
            val orientation = camera.getCameraCharacteristic(CC.SENSOR_ORIENTATION)
            if (orientation != 90 && orientation != 270) { diagnosticReason = "unsupported_sensor_orientation"; return@synchronized }
            val interop = Camera2Interop.Extender(builder)
            if (camera.getCameraCharacteristic(CC.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES)?.contains(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF) == true)
                interop.setCaptureRequestOption(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
            if (camera.getCameraCharacteristic(CC.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION)?.contains(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF) == true)
                interop.setCaptureRequestOption(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)
            val fps = camera.getCameraCharacteristic(CC.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
                ?.filter { it.lower <= 30 && it.upper >= 30 }?.minByOrNull { it.upper - it.lower }
            if (fps != null) interop.setCaptureRequestOption(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, fps)
            val modes = camera.getCameraCharacteristic(CC.DISTORTION_CORRECTION_AVAILABLE_MODES)
            undistort = camera.getCameraCharacteristic(CC.LENS_INTRINSIC_CALIBRATION)?.size == 5 &&
                camera.getCameraCharacteristic(CC.LENS_DISTORTION)?.size == 5 &&
                modes?.contains(CaptureRequest.DISTORTION_CORRECTION_MODE_OFF) == true
            if (undistort) interop.setCaptureRequestOption(CaptureRequest.DISTORTION_CORRECTION_MODE,
                CaptureRequest.DISTORTION_CORRECTION_MODE_OFF)
            else if (modes?.contains(CaptureRequest.DISTORTION_CORRECTION_MODE_FAST) == true)
                interop.setCaptureRequestOption(CaptureRequest.DISTORTION_CORRECTION_MODE, CaptureRequest.DISTORTION_CORRECTION_MODE_FAST)
            sessionId = UUID.randomUUID().toString()
            val worker = HandlerThread("navi-vio-imu").apply { start() }
            thread = worker
            val ownedSession = sessionId
            val events = object : SensorEventListener {
                override fun onSensorChanged(event: SensorEvent) {
                    if (!enabled || ownedSession != sessionId) return
                    val isGyro = event.sensor.type == Sensor.TYPE_GYROSCOPE
                    if (event.values.size < 3 || (0..2).any { !event.values[it].isFinite() }) return
                    if (isGyro) lastGyroAt = event.timestamp / 1_000_000 else lastAccelAt = event.timestamp / 1_000_000
                    engine?.addMotion(isGyro, event.timestamp, event.values[0], event.values[1], event.values[2])
                }
                override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
            }
            listener = events
            enabled = true; failed = false; diagnosticReason = "initializing"
            val handler = Handler(worker.looper)
            val a = sensors.registerListener(events, accel, 5000, handler)
            val g = sensors.registerListener(events, gyro, 5000, handler)
            if (!a || !g) { close(); diagnosticReason = "imu_registration_failed" }
        } catch (error: RuntimeException) {
            close(); diagnosticReason = "camera_metadata_unavailable"
            Log.w("NaviVio", diagnosticReason, error)
        }
    }

    fun captureTime(image: ImageProxy): Long =
        if (realtime) image.imageInfo.timestamp / 1_000_000L else SystemClock.elapsedRealtime()

    fun onImage(image: ImageProxy) = synchronized(lock) {
        if (!enabled || failed) return@synchronized
        try {
            val camera = info ?: return@synchronized
            val crop = image.cropRect
            val orientation = camera.getCameraCharacteristic(CC.SENSOR_ORIENTATION)!!
            val key = "${image.width},${image.height},$crop,$orientation"
            if (key != geometryKey) {
                engine?.close(); engine = null
                val active = checkNotNull(camera.getCameraCharacteristic(
                    if (undistort) CC.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE else CC.SENSOR_INFO_ACTIVE_ARRAY_SIZE))
                val factory = camera.getCameraCharacteristic(CC.LENS_INTRINSIC_CALIBRATION)
                val pre = camera.getCameraCharacteristic(CC.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE) ?: active
                val physical = camera.getCameraCharacteristic(CC.SENSOR_INFO_PHYSICAL_SIZE)
                val focal = camera.getCameraCharacteristic(CC.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull()
                val reference = if (undistort) pre else active
                val scale = maxOf(image.width.toDouble() / reference.width(), image.height.toDouble() / reference.height())
                val fx = factory?.get(0)?.times(scale) ?: checkNotNull(focal?.let { f -> physical?.let { f * scale * reference.width() / it.width } })
                val fy = factory?.get(1)?.times(scale) ?: fx
                val cx = factory?.get(2)?.let { (it - (reference.left - pre.left) + .5) * scale - (reference.width() * scale - image.width) / 2 - .5 } ?: (image.width - 1) / 2.0
                val cy = factory?.get(3)?.let { (it - (reference.top - pre.top) + .5) * scale - (reference.height() * scale - image.height) / 2 - .5 } ?: (image.height - 1) / 2.0
                val distortion = if (undistort) camera.getCameraCharacteristic(CC.LENS_DISTORTION)!!.map { it.toDouble() } else emptyList()
                val geometry = VioCameraGeometry(image.width, image.height, orientation, crop.left, crop.top, crop.right, crop.bottom,
                    fx, fy, cx, cy, distortion, if (undistort) factory!![4] * scale else 0.0)
                raster = geometry; geometryKey = key
                engine = PhoneVisualInertialTracker(geometry.fx, geometry.fy, geometry.cx, geometry.cy,
                    geometry.imageLeft, geometry.imageLeft + geometry.width, onRestart = {
                        diagnosticReason = "tracking_restarted"
                    }) { _, _, _ -> diagnosticReason = "tracking" }
                Log.i("NaviVio", "camera=${camera.cameraId} size=${geometry.width}x${geometry.height} undistort=$undistort factory=${factory != null}")
            }
            val geometry = raster ?: return@synchronized
            val plane = image.planes[0]
            val buffer = plane.buffer
            val start = buffer.position()
            val gray = ByteArray(geometry.stride * geometry.height)
            for (y in 0 until geometry.height) for (x in 0 until geometry.width) {
                val i = y * geometry.width + x
                val sx = geometry.sourceX[i]; val sy = geometry.sourceY[i]
                if (sx >= 0 && sy >= 0) {
                    val offset = start + sy * plane.rowStride + sx * plane.pixelStride
                    if (offset < buffer.limit()) gray[y * geometry.stride + geometry.imageLeft + x] = buffer.get(offset)
                }
            }
            val at = captureTime(image)
            lastImageAt = at
            engine?.addFrame(gray, at, 0f)
        } catch (error: RuntimeException) {
            failed = true; diagnosticReason = "image_pipeline_failed"
            Log.w("NaviVio", diagnosticReason, error)
        } catch (error: LinkageError) {
            failed = true; diagnosticReason = "native_library_unavailable"
            Log.w("NaviVio", diagnosticReason, error)
        }
    }

    data class NavigationSample(val observation: VioObservation, val reason: String, val latestPoseOffsetMs: Long? = null)

    fun navigationSample(at: Long): NavigationSample = synchronized(lock) {
        val tracker = engine
        val latestOffset = tracker?.lastPoseMillis?.takeIf { it >= 0 }?.minus(at)
        fun unavailable(reason: String, state: VioState) =
            NavigationSample(VioObservation(at, state), reason, latestOffset)

        if (!enabled || failed || tracker?.unavailable == true)
            return@synchronized unavailable(diagnosticReason, VioState.unavailable)

        val now = SystemClock.elapsedRealtime()
        val state = if (diagnosticReason == "initializing") VioState.initializing else VioState.recovering
        if (now - lastAccelAt !in 0..500 || now - lastGyroAt !in 0..500)
            return@synchronized unavailable("imu_stale", state)
        if (now - lastImageAt !in 0..1000)
            return@synchronized unavailable("analysis_frame_stale", state)
        if (latestOffset == null || tracker == null) return@synchronized unavailable(diagnosticReason, state)
        val pose = tracker.motionAt(at)
            ?: return@synchronized unavailable("no_pose_for_capture_time", state)
        NavigationSample(VioObservation(pose.capturedAt, VioState.tracking,
            VioPosition(sessionId + "-" + pose.generation, pose.x, pose.y, pose.z), pose.forwardX, pose.forwardY, pose.features),
            "aligned_pose", latestOffset)
    }

    fun observation(at: Long): VioObservation = navigationSample(at).observation

    fun status(): VioObservation {
        val tracker = engine
        val now = SystemClock.elapsedRealtime()
        val lastPose = tracker?.lastPoseMillis ?: -1L
        if (enabled && !failed && tracker?.unavailable == false && lastPose >= 0 && now - lastPose > 1500)
            return VioObservation(now, VioState.recovering)
        return observation(lastPose.takeIf { it >= 0 } ?: now)
    }

    override fun close() = synchronized(lock) {
        enabled = false
        listener?.let { sensors.unregisterListener(it) }; listener = null
        thread?.quitSafely(); thread = null
        engine?.close(); engine = null
        raster = null; geometryKey = ""; info = null; realtime = false
        lastImageAt = -1; lastAccelAt = -1; lastGyroAt = -1
    }
}
