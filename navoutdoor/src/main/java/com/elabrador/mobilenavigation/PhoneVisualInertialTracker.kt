package com.elabrador.mobilenavigation

import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import com.elabrador.mobilenavigation.archive.NavigationArchive
import com.intel.realsense.librealsense.DistortionType
import com.intel.realsense.librealsense.Extrinsic
import com.intel.realsense.librealsense.Intrinsic
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.abs
import kotlin.math.roundToLong

/** Tracks images and solves VINS on separate workers, as in the RealSense pipeline. */
class PhoneVisualInertialTracker @JvmOverloads constructor(
    fx: Float, fy: Float, cx: Float, cy: Float, private val imageLeft: Int, imageRight: Int,
    private val fixedExtrinsic: FixedExtrinsic? = null,
    private val onRestart: (Long) -> Unit = {},
    private val onPose: (Long, GlassesPose, Float) -> Unit
) : AutoCloseable {
    class FixedExtrinsic(rotationRowMajor: FloatArray, translationMeters: FloatArray) {
        // librealsense exposes rotations in column-major order.
        internal val value = Extrinsic(FloatArray(9) { rotationRowMajor[it % 3 * 3 + it / 3] },
            translationMeters.copyOf())
    }

    internal companion object {
        // The tracker emits features near 10 Hz. Bound a stalled solver to roughly one second of inputs.
        private const val MAX_PENDING_FEATURE_FRAMES = 10
        private val generations = AtomicLong()

        // UI diagnostics only. The native relative-pose solver needs >20 matches.
        // Having more features does not prove sufficient overlap or parallax.
        internal fun progress(failed: Boolean, ready: Boolean, now: Long, gyro: Long,
                              accel: Long, estimate: Long, fewSince: Long): Progress = when {
            failed -> Progress.FAILED
            gyro < 0 || accel < 0 || now - minOf(gyro, accel) >= 1000L -> Progress.IMU
            ready -> Progress.READY
            estimate >= 0 && now - estimate >= 1000L -> Progress.SOLVER
            fewSince >= 0 && now - fewSince >= 500L -> Progress.FEATURES
            else -> Progress.INITIALIZING
        }
    }

    private class EstimateWork(val engine: VinsMono, val frame: VinsMono.TrackedFrame,
                               val queuedAt: Long)

    private val intrinsic = Intrinsic(imageRight - imageLeft, MonocularDepth.HEIGHT, cx - imageLeft, cy,
        fx, fy, DistortionType.NONE.value(), FloatArray(5))
    private val trackingImage = ByteArray(intrinsic.width * intrinsic.height)
    private val samples = VinsInputBuffer()
    // ROS TF keeps a ten-second cache and interpolates between same-frame poses.
    private val poseHistory = VinsPoseHistory(10.0, Double.POSITIVE_INFINITY)
    private val poseLock = Any()
    private val featureThread = HandlerThread("phone-vins-features").apply { start() }
    private val featureWorker = Handler(featureThread.looper)
    private val estimatorThread = HandlerThread("phone-vins-estimator").apply { start() }
    private val estimatorWorker = Handler(estimatorThread.looper)
    private val drainingImages = AtomicBoolean(false)
    private val pendingEstimates = ArrayDeque<EstimateWork>()
    private var drainingEstimates = false
    private var droppedFeatures = 0L
    @Volatile private var closed = false
    @Volatile private var failed = false
    private var engine: VinsMono? = null
    @Volatile var generation = generations.incrementAndGet()
        private set
    private var lastReportAt = -1L
    @Volatile private var lastAcceptedAt = -1L
    private var lastAcceptedSegment: NavigationRecording.CameraSegment? = null

    fun hasRecentPose(now: Long): Boolean {
        val at = lastAcceptedAt
        return !closed && !failed && at >= 0 && now - at in 0L until 1500L
    }

    private var acceptedSinceReport = 0
    private var longestAcceptedGap = 0L

    enum class Progress { FAILED, IMU, FEATURES, SOLVER, INITIALIZING, READY, ROTATING }

    private val startupRotation = StartupRotation()
    @Volatile private var gyroAt = -1L
    @Volatile private var accelerometerAt = -1L
    @Volatile private var lastEstimateAt = -1L
    @Volatile private var lowFeatureSince = -1L

    fun startupProgress(now: Long): Progress = progress(failed, hasRecentPose(now), now,
        gyroAt, accelerometerAt, lastEstimateAt, lowFeatureSince).let {
        if (it == Progress.INITIALIZING && startupRotation.rapid(now)) Progress.ROTATING else it
    }

    fun addMotion(gyro: Boolean, timestampNanos: Long, x: Float, y: Float, z: Float) {
        if (closed || failed) return
        if (gyro) {
            gyroAt = timestampNanos / 1_000_000L
            startupRotation.sample(timestampNanos, x, y, z)
        } else accelerometerAt = timestampNanos / 1_000_000L
        val timestampMillis = timestampNanos / 1_000_000.0
        if (gyro) samples.addGyroscope(timestampMillis, x, y, z)
        else samples.addAccelerometer(timestampMillis, x, y, z)
    }

    @JvmOverloads
    fun addFrame(gray: ByteArray, capturedAt: Long, heading: Float,
                 recordingSegment: NavigationRecording.CameraSegment? = null) {
        if (closed || failed) return
        val stride = when (gray.size) {
            intrinsic.width * intrinsic.height -> intrinsic.width
            MonocularDepth.WIDTH * intrinsic.height -> MonocularDepth.WIDTH
            else -> return
        }
        samples.addImage(VinsInputBuffer.ImageSample(capturedAt / 1000.0, gray, intrinsic.width,
            intrinsic.height, stride, intrinsic, heading, recordingSegment))
        requestImageDrain()
    }

    private fun requestImageDrain() {
        if (closed || failed || !samples.hasImage() ||
            !drainingImages.compareAndSet(false, true)) return
        if (!featureWorker.post {
            try {
                while (!closed && !failed) {
                    val image = samples.pollImage() ?: break
                    track(image)
                }
            } catch (error: RuntimeException) {
                failed = true
                samples.clear()
                Log.w("PhoneVins", "Feature tracker failed", error)
            } catch (error: LinkageError) {
                failed = true
                samples.clear()
                Log.w("PhoneVins", "Native VINS unavailable", error)
            } finally {
                drainingImages.set(false)
                requestImageDrain()
            }
        }) drainingImages.set(false)
    }

    private fun track(input: VinsInputBuffer.ImageSample) {
        val local = engine ?: VinsMono(intrinsic, fixedExtrinsic?.value ?: Extrinsic(
            floatArrayOf(1f, 0f, 0f, 0f, -1f, 0f, 0f, 0f, -1f), FloatArray(3)),
            true, fixedExtrinsic != null).also {
            engine = it
            Log.i("PhoneVins", "extrinsic_mode=${if (fixedExtrinsic != null) 0 else 1}")
        }
        // The direct Camera2 raster is already packed. Preserve the padded fallback.
        val packed = input.stride == intrinsic.width
        if (!packed) for (row in 0 until intrinsic.height) {
            System.arraycopy(input.grayscale, row * input.stride + imageLeft, trackingImage,
                row * intrinsic.width, intrinsic.width)
        }
        val image = VinsInputBuffer.ImageSample(input.timestampSeconds,
            if (packed) input.grayscale else trackingImage, intrinsic.width,
            intrinsic.height, intrinsic.width, intrinsic, input.heading, input.recordingSegment)
        val features = local.track(image) {
            restartTracking((input.timestampSeconds * 1000).roundToLong())
        }
        // Only the native feature tracker reads grayscale pixels.
        if (features != null) enqueueEstimate(EstimateWork(local, features, SystemClock.elapsedRealtime()))
    }

    private fun enqueueEstimate(work: EstimateWork) = synchronized(poseLock) {
        if (closed || failed) return@synchronized
        if (pendingEstimates.size >= MAX_PENDING_FEATURE_FRAMES) {
            pendingEstimates.removeFirst()
            droppedFeatures++
        }
        pendingEstimates.addLast(work)
        if (!drainingEstimates) {
            drainingEstimates = estimatorWorker.post(::drainEstimates)
        }
    }

    private fun drainEstimates() {
        try {
            while (true) {
                val work = synchronized(poseLock) {
                    if (closed || failed) null else pendingEstimates.removeFirstOrNull()
                } ?: return
                val startedAt = SystemClock.elapsedRealtime()
                val estimate = work.engine.processPhone(samples, work.frame) { !closed && !failed }
                synchronized(poseLock) {
                    if (!closed && !failed && work.engine.isCurrent(work.frame)) {
                        publishEstimate(work.frame, estimate, startedAt - work.queuedAt,
                            SystemClock.elapsedRealtime() - startedAt)
                    }
                }
            }
        } catch (error: RuntimeException) {
            failed = true
            Log.w("PhoneVins", "Pose estimator failed", error)
        } catch (error: LinkageError) {
            failed = true
            Log.w("PhoneVins", "Native VINS unavailable", error)
        } finally {
            synchronized(poseLock) {
                drainingEstimates = !closed && !failed && pendingEstimates.isNotEmpty() &&
                    estimatorWorker.post(::drainEstimates)
            }
        }
    }

    // Called with poseLock held so a tracker restart cannot interleave with publication.
    private fun publishEstimate(features: VinsMono.TrackedFrame, estimate: VinsMono.Pose?,
                                queuedMillis: Long, solverMillis: Long) {
        val input = features.image
        val capturedAt = (input.timestampSeconds * 1000).roundToLong()
        if (estimate != null && !estimate.initialized && lastAcceptedAt >= 0) {
            retirePoseGeneration(capturedAt, "estimator_reinitializing")
        }
        val pose = estimate?.takeIf { it.initialized && abs(it.timestamp - input.timestampSeconds) < 0.030 }
        val featureCount = features.features.size / NativeVinsFeatureTracker.FEATURE_RECORD_LENGTH
        lastEstimateAt = capturedAt
        lowFeatureSince = if (featureCount > 20) -1L else lowFeatureSince.takeIf { it >= 0L } ?: capturedAt
        var firstAcceptedPose = false
        if (pose != null && capturedAt > lastAcceptedAt) {
            val result = toGlassesPose(pose, featureCount)
            if (result != null) {
                poseHistory.add(pose)
                if (lastAcceptedAt >= 0L) {
                    longestAcceptedGap = maxOf(longestAcceptedGap, capturedAt - lastAcceptedAt)
                }
                firstAcceptedPose = lastAcceptedAt < 0L ||
                    (input.recordingSegment != null && input.recordingSegment !== lastAcceptedSegment)
                lastAcceptedSegment = input.recordingSegment
                lastAcceptedAt = capturedAt
                acceptedSinceReport++
                onPose(capturedAt, result, input.heading)
            }
        }
        val recording = input.recordingSegment
        if (recording != null) NavigationRecording.safe {
            NavigationRecording.vins(estimate, features, generation, NavigationRecording.j(
                "capture_elapsed_ms", capturedAt, "first_accepted_pose", firstAcceptedPose,
                "accepted", pose != null && capturedAt == lastAcceptedAt,
                "time_offset_seconds", engine?.currentTimeOffsetSeconds(),
                "extrinsic_mode", if (fixedExtrinsic != null) 0 else 1,
                "queued_ms", queuedMillis, "solver_ms", solverMillis,
                "tracked_features", featureCount, "gyro_last_ms", gyroAt, "accel_last_ms", accelerometerAt))
        }
        if (firstAcceptedPose || capturedAt - lastReportAt >= 1000L) {
            lastReportAt = capturedAt
            val status = samples.status()
            NavigationRecording.safe {
                NavigationRecording.resources(status, recording)
            }
            Log.i("PhoneVins", "capture_ms=$capturedAt images=${status.images} imu=${status.unifiedImu}" +
                " paired=${status.pairedImages} dropped=${status.droppedImages} queued=${status.queuedImages}" +
                " feature_queued=${pendingEstimates.size} feature_dropped=$droppedFeatures" +
                " feature_wait_ms=$queuedMillis solver_ms=$solverMillis" +
                " features=$featureCount native_initialized=${estimate?.initialized}" +
                " pose_delta_ms=${estimate?.let { (it.timestamp - input.timestampSeconds) * 1000 }}" +
                " accepted_since_report=$acceptedSinceReport last_accepted_ms=$lastAcceptedAt" +
                " longest_accepted_gap_ms=$longestAcceptedGap generation=$generation")
            acceptedSinceReport = 0
            longestAcceptedGap = 0L
        }
    }

    private fun restartTracking(capturedAt: Long) = synchronized(poseLock) {
        if (closed) return@synchronized
        pendingEstimates.clear()
        samples.clearImu()
        retirePoseGeneration(capturedAt, "tracker_timestamp_gap")
    }

    private fun retirePoseGeneration(capturedAt: Long, reason: String) {
        generation = generations.incrementAndGet()
        poseHistory.clear()
        lastReportAt = -1L
        lastAcceptedAt = -1L
        lastEstimateAt = -1L
        lowFeatureSince = -1L
        acceptedSinceReport = 0
        longestAcceptedGap = 0L
        Log.i("PhoneVins", "tracker_restart source=$reason capture_ms=$capturedAt generation=$generation")
        NavigationRecording.safe {
            val recording = NavigationRecording.capture(NavigationRecording.PHONE, capturedAt)
            NavigationRecording.cameraEvent(recording, "phone_vins_restart", NavigationRecording.j(
                "reason", reason, "capture_elapsed_ms", capturedAt, "generation", generation))
        }
        onRestart(capturedAt)
    }

    /** Capture-time lookup within the current coordinate generation. */
    @JvmOverloads
    fun poseAt(capturedAt: Long, captureGeneration: Long = generation): GlassesPose? = synchronized(poseLock) {
        if (closed || failed || captureGeneration != generation) null
        else poseHistory.at(capturedAt / 1000.0)?.let { toGlassesPose(it, 0) }
    }

    fun isCurrent(pose: GlassesPose): Boolean = synchronized(poseLock) {
        isCurrentGeneration(pose.generation)
    }

    fun isCurrentGeneration(captureGeneration: Long): Boolean =
        !closed && !failed && captureGeneration == generation

    private fun toGlassesPose(pose: VinsMono.Pose, featureCount: Int): GlassesPose? {
        val matrix = pose.cameraToWorld()
        if (matrix.any { !it.isFinite() }) return null
        // The shared mapper converts optical-map axes to east, north and up.
        // VINS is already level, so pass its position and rotation through that inverse.
        val rotation = doubleArrayOf(
            matrix[0].toDouble(), matrix[1].toDouble(), matrix[2].toDouble(),
            -matrix[8].toDouble(), -matrix[9].toDouble(), -matrix[10].toDouble(),
            matrix[4].toDouble(), matrix[5].toDouble(), matrix[6].toDouble()
        )
        return GlassesPose(generation, rotation,
            doubleArrayOf(matrix[3].toDouble(), -matrix[11].toDouble(), matrix[7].toDouble()),
            featureCount)
    }

    override fun close() {
        synchronized(poseLock) {
            if (closed) return
            closed = true
            samples.clear()
            pendingEstimates.clear()
            poseHistory.clear()
        }
        featureWorker.post {
            estimatorWorker.post {
                engine?.close()
                estimatorThread.quitSafely()
            }
            featureThread.quitSafely()
        }
    }
}
