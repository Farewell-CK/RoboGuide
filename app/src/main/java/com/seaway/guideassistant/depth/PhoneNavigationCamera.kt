package com.seaway.guideassistant.depth

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.StreamConfigurationMap
import android.media.Image
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.util.Range
import android.util.Size
import com.elabrador.mobilenavigation.MonocularDepth
import com.elabrador.mobilenavigation.NavigationRecording
import com.elabrador.mobilenavigation.archive.NavigationArchive
import kotlin.math.atan2
import kotlin.math.hypot

/** Feeds timestamped, upright images and the associated phone attitude to navigation. */
internal class PhoneNavigationCamera(
    context: Context,
    private val onFrame: (Frame) -> Unit,
    private val onMotion: (Boolean, Long, Float, Float, Float) -> Unit,
    private val onError: () -> Unit
) : AutoCloseable, SensorEventListener {
    data class Frame(
        val capturedAt: Long,
        val colors: IntArray,
        val vinsImage: VinsImage,
        val focal: Float,
        val focalY: Float,
        val cx: Float,
        val cy: Float,
        val magneticHeading: Float,
        val imuTurn: Float,
        val cameraToInertial: FloatArray?,
        val imageLeft: Int,
        val imageRight: Int,
        val cameraId: String,
        val calibrationReference: CalibrationImage?,
        val recordingSegment: NavigationRecording.CameraSegment?,
        val cameraFrameNumber: Long,
        val captureNanos: Long
    )

    data class CalibrationImage(val width: Int, val fx: Float, val fy: Float, val cx: Float, val cy: Float)

    data class VinsImage(val gray: ByteArray, val calibration: CalibrationImage, val imageLeft: Int)

    private val camera = context.getSystemService(CameraManager::class.java)
    private val sensors = context.getSystemService(SensorManager::class.java)
    private val cameraThread = HandlerThread("phone-camera").apply { start() }
    private val cameraHandler = Handler(cameraThread.looper)
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var closed = false
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    @Volatile private var reader: ImageReader? = null
    private var lastImage = 0L
    private var lastReport = 0L
    private var frameCount = 0L
    private var lastRecordedSegment: NavigationRecording.CameraSegment? = null
    private var lastRecordedReader: ImageReader? = null
    private var maxImageGap = 0L
    private var rearId: String? = null
    private val rotation = FloatArray(9)
    private var magneticHeading = Float.NaN
    private var magneticAt = 0L
    private var initialHeading = Float.NaN
    private var relativeTurn = Float.NaN
    private val attitudes = ArrayDeque<Attitude>()

    private data class Attitude(val timestamp: Long, val matrix: FloatArray, val turn: Float)

    @SuppressLint("MissingPermission")
    fun start() {
        cameraHandler.post {
            try {
                val rear = camera.cameraIdList.first {
                    camera.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) ==
                        CameraCharacteristics.LENS_FACING_BACK
                }
                rearId = rear
                register(Sensor.TYPE_ROTATION_VECTOR, 20_000)
                register(Sensor.TYPE_GAME_ROTATION_VECTOR, 10_000, required = true)
                register(Sensor.TYPE_ACCELEROMETER, 5_000)
                register(Sensor.TYPE_GYROSCOPE, 5_000)
                openRearCamera(allowWide = true)
            } catch (error: Exception) {
                fail(error)
            }
        }
    }

    private class Lens(
        val properties: CameraCharacteristics,
        val orientation: Int,
        val legacySize: Size,
        val streams: StreamConfigurationMap
    ) {
        val legacyGeometry = ImageGeometry(legacySize, orientation, properties)

        fun supportsSquare(): Boolean =
            SQUARE_SIZE in streams.getOutputSizes(ImageFormat.YUV_420_888).orEmpty() &&
                streams.getOutputMinFrameDuration(ImageFormat.YUV_420_888, SQUARE_SIZE) <= MAX_SQUARE_FRAME_DURATION_NS
    }

    private fun describeLens(properties: CameraCharacteristics): Lens {
        check(properties.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE) ==
            CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME)
        val orientation = properties.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90
        check(orientation == 90 || orientation == 270)
        val streams = checkNotNull(properties.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP))
        val availableSizes = streams.getOutputSizes(ImageFormat.YUV_420_888).orEmpty()
        val legacySize = availableSizes.firstOrNull { it == Size(640, 480) }
            ?: availableSizes.filter { it.width * 3 == it.height * 4 }
                .minByOrNull { kotlin.math.abs(it.width - 640) }
            ?: error("No 4:3 rear-camera YUV stream")
        return Lens(properties, orientation, legacySize, streams)
    }

    @SuppressLint("MissingPermission")
    private fun openRearCamera(allowWide: Boolean, preferSquare: Boolean = true) {
        val rear = checkNotNull(rearId)
        val properties = camera.getCameraCharacteristics(rear)
        val primary = describeLens(properties)
        val physical = if (allowWide) properties.physicalCameraIds.mapNotNull { id ->
            runCatching { id to describeLens(camera.getCameraCharacteristics(id)) }.getOrNull()
        }.filter { (_, lens) ->
            // Do not request an auxiliary sensor without a wider view or matching stream size.
            lens.legacySize == primary.legacySize && lens.legacyGeometry.fx < primary.legacyGeometry.fx * 0.85f
        }.minByOrNull { (_, lens) -> lens.legacyGeometry.fx } else null
        val lens = physical?.second ?: primary
        val physicalId = physical?.first
        val useSquare = preferSquare && primary.supportsSquare() && lens.supportsSquare()
        val size = if (useSquare) SQUARE_SIZE else lens.legacySize
        val tracking = if (useSquare) ImageGeometry(size, lens.orientation, lens.properties) else lens.legacyGeometry
        val cropTop = if (useSquare) 270 else 0
        val geometry = if (useSquare) ImageGeometry(size, lens.orientation, lens.properties, cropTop) else tracking
        val calibrationReference = lens.legacyGeometry.calibrationImage.takeIf { useSquare }
        val autofocus = lens.properties.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)
            ?.contains(CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO) == true
        val logicalRanges = properties.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
            .orEmpty()
        val physicalRanges = lens.properties.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
            .orEmpty()
        val targetFps = logicalRanges.filter { it.upper in 24..30 && it.lower >= 20 &&
            (physicalRanges.isEmpty() || it in physicalRanges) }
            .maxWithOrNull(compareBy<Range<Int>> { it.lower }.thenBy { it.upper })
        Log.i(TAG, "camera=$rear physical=${physicalId ?: "default"} input=$size" +
            " picture_width=${geometry.imageRight - geometry.imageLeft} fx=${geometry.fx} fy=${geometry.fy}" +
            " cx=${geometry.cx} cy=${geometry.cy} crop_top=$cropTop" +
            " vins_width=${tracking.calibrationImage.width} vins_fx=${tracking.fx} vins_fy=${tracking.fy}" +
            " vins_cx=${tracking.cx} vins_cy=${tracking.cy} requested_fps=$targetFps timestamp=REALTIME queue=fifo")
        lastImage = 0L
        lastReport = 0L
        frameCount = 0L
        maxImageGap = 0L
        val imageReader = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 3).apply {
            setOnImageAvailableListener({ source ->
                if (closed || reader !== source) return@setOnImageAvailableListener
                try {
                    // The feature tracker needs intermediate frames when callbacks briefly fall behind.
                    source.acquireNextImage()?.use { frame ->
                        receive(frame, source, geometry, tracking, physicalId ?: rear, calibrationReference)
                    }
                } catch (error: RuntimeException) {
                    if (!closed) fail(error)
                }
            }, cameraHandler)
        }
        reader = imageReader
        try {
            camera.openCamera(rear, deviceCallback(imageReader, physicalId, autofocus, targetFps), cameraHandler)
        } catch (error: Exception) {
            retryCamera(imageReader, physicalId, error)
        }
    }

    private fun retryCamera(source: ImageReader, physicalId: String?, error: Throwable) {
        if (closed || reader !== source) return
        val usedSquare = source.width == SQUARE_SIZE.width && source.height == SQUARE_SIZE.height
        if (!usedSquare && physicalId == null) {
            fail(error)
            return
        }
        Log.w(TAG, "Rear camera stream rejected: ${source.width}x${source.height} physical=$physicalId", error)
        reader = null
        session?.close()
        session = null
        device?.close()
        device = null
        source.close()
        cameraHandler.postDelayed({
            if (!closed) {
                try {
                    openRearCamera(allowWide = usedSquare && physicalId != null, preferSquare = false)
                } catch (failure: Exception) {
                    fail(failure)
                }
            }
        }, 150)
    }

    private fun register(type: Int, periodUs: Int, required: Boolean = false) {
        val sensor = sensors.getDefaultSensor(type)
        val registered = sensor != null && sensors.registerListener(this, sensor, periodUs, cameraHandler)
        check(registered || !required) { "Required phone motion sensor unavailable: $type" }
    }

    private fun deviceCallback(source: ImageReader, physicalId: String?, autofocus: Boolean,
                               targetFps: Range<Int>?) = object : CameraDevice.StateCallback() {
        @Suppress("DEPRECATION")
        override fun onOpened(opened: CameraDevice) {
            if (closed || reader !== source) {
                opened.close()
                return
            }
            device = opened
            try {
                val surface = source.surface
                val request = opened.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                    addTarget(surface)
                    targetFps?.let { set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, it) }
                    if (autofocus) set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
                    set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
                    set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)
                }.build()
                val output = OutputConfiguration(surface)
                if (physicalId != null) output.setPhysicalCameraId(physicalId)
                opened.createCaptureSessionByOutputConfigurations(listOf(output), object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(configured: CameraCaptureSession) {
                        if (closed || reader !== source) {
                            configured.close()
                            return
                        }
                        session = configured
                        try {
                            configured.setRepeatingRequest(request, null, cameraHandler)
                        } catch (error: Exception) {
                            retryCamera(source, physicalId, error)
                        }
                    }

                    override fun onConfigureFailed(configured: CameraCaptureSession) {
                        configured.close()
                        retryCamera(source, physicalId, IllegalStateException("Unable to configure rear camera"))
                    }
                }, cameraHandler)
            } catch (error: Exception) {
                retryCamera(source, physicalId, error)
            }
        }

        override fun onDisconnected(opened: CameraDevice) {
            opened.close()
            if (!closed && reader === source) fail(IllegalStateException("Rear camera disconnected"))
        }

        override fun onError(opened: CameraDevice, error: Int) {
            opened.close()
            retryCamera(source, physicalId, IllegalStateException("Rear camera error $error"))
        }
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (closed) return
        val values = event.values
        when (event.sensor.type) {
            Sensor.TYPE_GYROSCOPE, Sensor.TYPE_ACCELEROMETER -> {
                val gyro = event.sensor.type == Sensor.TYPE_GYROSCOPE
                onMotion(gyro, event.timestamp, values[0], values[1], values[2])
                NavigationRecording.safe {
                    NavigationRecording.phoneImu(gyro, event.timestamp, values[0], values[1], values[2])
                }
            }
            Sensor.TYPE_GAME_ROTATION_VECTOR -> {
                val bearing = opticalBearing(values)
                val cameraAttitude = FloatArray(9) { i -> if (i % 3 == 0) rotation[i] else -rotation[i] }
                if (bearing.isFinite() && !initialHeading.isFinite()) initialHeading = bearing
                relativeTurn = (bearing - initialHeading + 540f) % 360f - 180f
                attitudes.addLast(Attitude(event.timestamp, cameraAttitude, relativeTurn))
                while (attitudes.size > 40) attitudes.removeFirst()
            }
            Sensor.TYPE_ROTATION_VECTOR -> {
                magneticHeading = opticalBearing(values)
                magneticAt = event.timestamp
            }
        }
    }

    override fun onAccuracyChanged(sensor: Sensor, accuracy: Int) = Unit

    private fun opticalBearing(values: FloatArray): Float {
        SensorManager.getRotationMatrixFromVector(rotation, values)
        val east = -rotation[2]
        val north = -rotation[5]
        if (hypot(east, north) < 0.25f) return Float.NaN
        return Math.toDegrees(atan2(east.toDouble(), north.toDouble())).toFloat()
    }

    private fun receive(image: Image, source: ImageReader, geometry: ImageGeometry, tracking: ImageGeometry, cameraId: String,
                        calibrationReference: CalibrationImage?) {
        val timestamp = image.timestamp
        val interval = timestamp - lastImage
        if (timestamp <= 0L || interval == 0L) return
        val receivedAt = SystemClock.elapsedRealtimeNanos()
        if (interval < 0L) {
            // Forward the discontinuity to VINS rather than dropping it at the camera boundary.
            lastReport = 0L
            maxImageGap = 0L
        } else if (lastImage != 0L) {
            maxImageGap = maxOf(maxImageGap, interval)
        }
        lastImage = timestamp
        frameCount++
        val trackingGray = ByteArray(WIDTH * HEIGHT) { 120.toByte() }
        val colors = geometry.decodeColors(image, trackingGray.takeIf { tracking === geometry })
        if (tracking !== geometry) tracking.decodeGray(image.planes[0], trackingGray)
        val number = frameCount
        val recording = NavigationRecording.capture(NavigationRecording.PHONE, timestamp / 1_000_000L)
        if (recording != null) NavigationRecording.safe {
            if (lastRecordedSegment !== recording || lastRecordedReader !== source) {
                lastRecordedSegment = recording
                lastRecordedReader = source
                val geometryInfo = { g: ImageGeometry ->
                    NavigationArchive.json("fx_px", g.fx, "fy_px", g.fy, "cx_px", g.cx, "cy_px", g.cy,
                        "valid_left", g.imageLeft, "valid_right", g.imageRight)
                }
                NavigationRecording.cameraEvent(recording, "recording.camera_configuration", NavigationArchive.json(
                    "camera_id", cameraId, "source_width", image.width, "source_height", image.height,
                    "sensor_orientation_degrees", geometry.orientation,
                    "model_canvas_width", WIDTH, "model_canvas_height", HEIGHT,
                    "depth_and_semantic", geometryInfo(geometry), "vins", geometryInfo(tracking),
                    "timebase", "android_elapsed_realtime_nanos"))
            }
            NavigationRecording.phoneVideo(recording, image, geometry.orientation, number)
        }
        val vinsImage = VinsImage(trackingGray, tracking.calibrationImage, tracking.imageLeft)
        val heading = magneticHeading.takeIf { kotlin.math.abs(timestamp - magneticAt) < 200_000_000L } ?: Float.NaN
        val attitude = attitudes.minByOrNull { kotlin.math.abs(it.timestamp - timestamp) }
            ?.takeIf { kotlin.math.abs(it.timestamp - timestamp) < 120_000_000L }
        val turn = attitude?.turn ?: Float.NaN
        if (timestamp - lastReport >= 1_000_000_000L) {
            val preparedAt = SystemClock.elapsedRealtimeNanos()
            lastReport = timestamp
            Log.i(TAG, "frame_ms=${timestamp / 1_000_000L} imu_turn=$turn imu_present=${attitude != null}" +
                " frames=$frameCount max_image_gap_ms=${maxImageGap / 1_000_000.0}" +
                " image_age_ms=${(receivedAt - timestamp) / 1_000_000.0}" +
                " prepare_ms=${(preparedAt - receivedAt) / 1_000_000.0}")
            maxImageGap = 0L
        }
        main.post {
            if (!closed && reader === source)
                onFrame(Frame(timestamp / 1_000_000L, colors, vinsImage, geometry.fx, geometry.fy, geometry.cx, geometry.cy,
                heading, turn, attitude?.matrix, geometry.imageLeft, geometry.imageRight, cameraId, calibrationReference,
                recording, number, timestamp))
        }
    }

    private fun fail(error: Throwable) {
        if (closed) return
        Log.w(TAG, "Phone camera pipeline failed", error)
        main.post { if (!closed) onError() }
    }

    override fun close() {
        if (closed) return
        closed = true
        cameraHandler.post {
            sensors.unregisterListener(this)
            session?.close()
            device?.close()
            reader?.close()
            cameraThread.quitSafely()
        }
    }

    private class ImageGeometry(size: Size, val orientation: Int, properties: CameraCharacteristics, cropTop: Int = 0) {
        private val rawWidth = size.width
        private val rawHeight = size.height
        private val square = size == SQUARE_SIZE
        private val sampleOffset = if (square) 0.5f else 0f
        private val raster = PhoneCameraRaster(rawWidth, rawHeight, orientation == 90, sampleOffset, cropTop)
        val imageLeft = raster.imageLeft
        val imageRight = raster.imageRight

        val fx: Float
        val fy: Float
        val cx: Float
        val cy: Float
        val calibrationImage: CalibrationImage

        init {
            val active = checkNotNull(properties.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE))
            val calibrated = properties.get(CameraCharacteristics.LENS_INTRINSIC_CALIBRATION)
            val preCorrection = properties.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE) ?: active
            val focalLength = properties.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)?.firstOrNull()
            val physical = properties.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
            val sensorScaleX = rawWidth.toFloat() / preCorrection.width()
            val sensorScaleY = rawHeight.toFloat() / preCorrection.height()
            // A square Camera2 stream is a center crop of the active array, then resized.
            val streamScale = if (square) maxOf(sensorScaleX, sensorScaleY) else minOf(sensorScaleX, sensorScaleY)
            val physicalFx = if (focalLength != null && physical != null) {
                val activeWidthInStream = if (square) preCorrection.width() * streamScale else rawWidth.toFloat()
                focalLength * activeWidthInStream / physical.width
            } else null
            val rawFx = calibrated?.get(0)?.times(streamScale) ?: checkNotNull(physicalFx)
            val rawFy = calibrated?.get(1)?.times(streamScale) ?: rawFx
            val rawCx = calibrated?.get(2)?.let {
                (it - preCorrection.exactCenterX()) * streamScale + rawWidth / 2f - sampleOffset
            }
                ?: (rawWidth - 1) / 2f
            val rawCy = calibrated?.get(3)?.let {
                (it - preCorrection.exactCenterY()) * streamScale + rawHeight / 2f - sampleOffset
            }
                ?: (rawHeight - 1) / 2f
            fx = rawFy * raster.scale
            fy = rawFx * raster.scale
            cx = raster.principalX(rawCy)
            cy = raster.principalY(rawCx)
            calibrationImage = CalibrationImage(imageRight - imageLeft, fx, fy, cx - imageLeft, cy)
        }

        fun decodeGray(luma: Image.Plane, gray: ByteArray) {
            val buffer = luma.buffer
            val start = buffer.position()
            val rowOffsets = raster.sourceRows
            for (y in 0 until HEIGHT) {
                val rawColumn = start + raster.sourceCols[y] * luma.pixelStride
                val target = y * WIDTH + imageLeft
                for (x in rowOffsets.indices) {
                    gray[target + x] = buffer.get(rawColumn + rowOffsets[x] * luma.rowStride)
                }
            }
        }

        fun decodeColors(image: Image, gray: ByteArray?): IntArray {
            val colors = IntArray(WIDTH * HEIGHT) { 0xff7b7468.toInt() }
            val (luma, blue, red) = image.planes
            val yBuffer = luma.buffer
            val uBuffer = blue.buffer
            val vBuffer = red.buffer
            val yStart = yBuffer.position()
            val uStart = uBuffer.position()
            val vStart = vBuffer.position()
            for (y in 0 until HEIGHT) {
                val column = raster.sourceCols[y]
                val rowStart = y * WIDTH
                val yColumn = yStart + column * luma.pixelStride
                val uColumn = uStart + column / 2 * blue.pixelStride
                val vColumn = vStart + column / 2 * red.pixelStride
                for (x in imageLeft until imageRight) {
                    val row = raster.sourceRows[x - imageLeft]
                    val index = rowStart + x
                    val luminance = yBuffer.get(yColumn + row * luma.rowStride)
                    gray?.set(index, luminance)
                    val level = ((luminance.toInt() and 255) - 16).coerceAtLeast(0) * 298
                    val u = (uBuffer.get(uColumn + row / 2 * blue.rowStride).toInt() and 255) - 128
                    val v = (vBuffer.get(vColumn + row / 2 * red.rowStride).toInt() and 255) - 128
                    val r = ((level + 409 * v + 128) shr 8).coerceIn(0, 255)
                    val g = ((level - 100 * u - 208 * v + 128) shr 8).coerceIn(0, 255)
                    val b = ((level + 516 * u + 128) shr 8).coerceIn(0, 255)
                    colors[index] = 0xff000000.toInt() or (r shl 16) or (g shl 8) or b
                }
            }
            return colors
        }
    }

    companion object {
        private const val TAG = "PhoneNavigation"
        private val SQUARE_SIZE = Size(1080, 1080)
        private const val MAX_SQUARE_FRAME_DURATION_NS = 1_000_000_000L / 24
        private const val WIDTH = MonocularDepth.WIDTH
        private const val HEIGHT = MonocularDepth.HEIGHT
    }
}
