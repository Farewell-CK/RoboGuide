package com.elabrador.mobilenavigation

import android.util.Log
import org.opencv.android.OpenCVLoader
import org.opencv.calib3d.Calib3d
import org.opencv.core.Core
import org.opencv.core.CvType
import org.opencv.core.DMatch
import org.opencv.core.Mat
import org.opencv.core.MatOfByte
import org.opencv.core.MatOfDMatch
import org.opencv.core.MatOfDouble
import org.opencv.core.MatOfFloat
import org.opencv.core.MatOfKeyPoint
import org.opencv.core.MatOfPoint
import org.opencv.core.MatOfPoint2f
import org.opencv.core.MatOfPoint3f
import org.opencv.core.Point
import org.opencv.core.Point3
import org.opencv.core.Size
import org.opencv.core.TermCriteria
import org.opencv.features2d.BFMatcher
import org.opencv.features2d.ORB
import org.opencv.imgproc.Imgproc
import org.opencv.video.Video
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.hypot
import kotlin.math.roundToInt

/** Tracks RGB on the capture worker and seeds metric landmarks using same-frame depth. */
class GlassesPoseTracker(private val cameraIntrinsics: DoubleArray? = null) : AutoCloseable {
    class Frame internal constructor(
        val capturedAt: Long, val pose: GlassesPose?, internal val gray: ByteArray, internal val generation: Long,
        internal val cameraToInertial: FloatArray?
    )

    private data class Anchor(
        val capturedAt: Long, val image: Mat, val pixels: MatOfPoint2f,
        val points: Array<Point3>, val pose: GlassesPose,
        val descriptors: Mat, val descriptorPoints: Array<Point3>, val cameraToInertial: FloatArray?
    ) {
        fun release() {
            pixels.release()
            image.release()
            descriptors.release()
        }
    }

    private data class PoseFit(val pose: GlassesPose, val inliers: IntArray)

    companion object {
        private val phoneMapGenerations = AtomicLong()
        internal fun nextPhoneGeneration(): Long = phoneMapGenerations.incrementAndGet()
        private const val WIDTH = MonocularDepth.WIDTH
        private const val HEIGHT = MonocularDepth.HEIGHT
        private const val MIN_FEATURES = 24
        private const val MIN_INERTIAL_FEATURES = 12
        private const val MAX_ANCHORS = 7
        private const val MAX_KEYFRAMES = 8
        private const val RECOVERY_INTERVAL_MS = 200L
        private const val REINITIALIZE_AFTER_MS = 8_000L
        private const val PHONE_REBUILD_CHECK_AFTER_MS = 1_200L
        private const val PHONE_REBUILD_PAIR_MAX_GAP_MS = 1_600L
        private const val TAG = "GlassesPose"
    }

    private val maxDepth = if (cameraIntrinsics != null) 10.0 else 6.0
    private val matchMinimum = if (cameraIntrinsics != null) MIN_INERTIAL_FEATURES else MIN_FEATURES
    private val available = OpenCVLoader.initLocal()
    private val anchors = ArrayDeque<Anchor>()
    private val keyframes = ArrayDeque<Anchor>()
    private var flowAnchor: Anchor? = null
    private var rebuildCandidate: Anchor? = null
    private val orb by lazy { ORB.create(600) }
    private val matcher by lazy { BFMatcher.create(Core.NORM_HAMMING, false) }
    private var generation = 0L
    private var lastValidAt = -1L
    private var lastPosition: GlassesPose? = null
    private var lastReportAt = -1L
    private var lastReportTracked = false
    private var lastRecoveryAt = -RECOVERY_INTERVAL_MS
    private var focal = Float.NaN

    fun track(grayBytes: ByteArray, focalPx: Float, capturedAt: Long, cameraToInertial: FloatArray? = null): Frame {
        if (!available) return Frame(capturedAt, null, grayBytes, generation, cameraToInertial)
        if (focal != focalPx) {
            reset()
            focal = focalPx
        }
        val gray = grayMat(grayBytes)
        var reidentified = false
        val pose = try {
            val latest = anchors.lastOrNull()
            val flow = flowAnchor?.takeIf { it.capturedAt > (latest?.capturedAt ?: -1L) }
            flow?.let { estimate(it, gray, focalPx, capturedAt, cameraToInertial) }
                ?: anchors.asReversed().take(2).firstNotNullOfOrNull { estimate(it, gray, focalPx, capturedAt, cameraToInertial) }
                ?: if (latest != null && capturedAt - lastRecoveryAt >= RECOVERY_INTERVAL_MS) {
                    lastRecoveryAt = capturedAt
                    recover(gray, focalPx, capturedAt, cameraToInertial).also { reidentified = it != null }
                } else null
        } finally {
            gray.release()
        }
        if (pose != null) {
            rebuildCandidate?.release()
            rebuildCandidate = null
            lastValidAt = capturedAt
            lastPosition = pose
        }
        if (capturedAt - lastReportAt >= 1000 || (pose != null) != lastReportTracked || reidentified) {
            lastReportAt = capturedAt
            lastReportTracked = pose != null
            Log.i(TAG, "capture_ms=$capturedAt tracked=${pose != null} generation=$generation " +
                "inliers=${pose?.inliers ?: 0} anchors=${anchors.size} keyframes=${keyframes.size} " +
                "x_m=${pose?.position?.get(0)} z_m=${pose?.position?.get(2)} " +
                "yaw_deg=${pose?.let { Math.toDegrees(atan2(it.rotation[2], it.rotation[8])) }} " +
                "relocalized=$reidentified")
        }
        return Frame(capturedAt, pose, grayBytes, generation, cameraToInertial)
    }

    fun addDepth(frame: Frame, depth: FloatArray): GlassesPose? {
        if (!available || !focal.isFinite() || frame.generation != generation || depth.size != WIDTH * HEIGHT ||
            (anchors.lastOrNull()?.capturedAt ?: -1L) >= frame.capturedAt) return null
        val framePose = frame.pose
        val replacingMap = framePose == null && anchors.isNotEmpty()
        val gap = frame.capturedAt - lastValidAt
        val earliestRebuild = if (cameraIntrinsics != null) PHONE_REBUILD_CHECK_AFTER_MS else REINITIALIZE_AFTER_MS
        if (replacingMap && gap < earliestRebuild) return null

        val maskBytes = ByteArray(depth.size) { if (depth[it] in 0.25..maxDepth) 255.toByte() else 0 }
        val mask = grayMat(maskBytes)
        val gray = grayMat(frame.gray)
        val corners = MatOfPoint()
        val keypoints = MatOfKeyPoint()
        val descriptors = Mat()
        val (pixels, descriptorPixels) = try {
            Imgproc.goodFeaturesToTrack(gray, corners, 280, 0.008, 7.0, mask, 5)
            orb.detectAndCompute(gray, mask, keypoints, descriptors)
            corners.toArray() to keypoints.toArray().map { it.pt }.toTypedArray()
        } catch (error: RuntimeException) {
            gray.release()
            descriptors.release()
            throw error
        } finally {
            corners.release()
            keypoints.release()
            mask.release()
        }
        if (pixels.size < MIN_FEATURES || ((replacingMap || cameraIntrinsics != null) && !spansImage(pixels))) {
            gray.release()
            descriptors.release()
            return framePose
        }
        var retained = false
        try {
            if (replacingMap && gap < REINITIALIZE_AFTER_MS &&
                !confirmRebuild(frame, pixels, descriptorPixels, depth, gray, descriptors)) return null
            if (framePose == null) {
                if (replacingMap) {
                    Log.i(TAG, "reinitializing previous_generation=$generation gap_ms=$gap" +
                        " confirmed_new_view=${gap < REINITIALIZE_AFTER_MS}")
                }
                val frameFocal = focal
                reset()
                focal = frameFocal
                lastValidAt = frame.capturedAt
            }
            val pose = framePose ?: GlassesPose.origin(generation)
            val points = depthPoints(pixels, depth)
            val descriptorPoints = depthPoints(descriptorPixels, depth)
            anchors.add(Anchor(frame.capturedAt, gray, MatOfPoint2f(*pixels),
                points, pose, descriptors, descriptorPoints, frame.cameraToInertial))
            retained = true
            if (cameraIntrinsics != null && framePose == null) {
                Log.i("PhonePose", "initialized capture_ms=${frame.capturedAt} generation=$generation features=${pixels.size} imu=${frame.cameraToInertial != null}")
            }
            if (anchors.size > MAX_ANCHORS) retainKeyframe(anchors.removeFirst())
            return pose
        } finally {
            if (!retained) {
                gray.release()
                descriptors.release()
            }
        }
    }

    // A new coordinate origin needs two independently observed frames when the old map
    // is briefly unavailable. Keep it out of tracking until the pair has a metric fit.
    private fun confirmRebuild(frame: Frame, pixels: Array<Point>, descriptorPixels: Array<Point>,
                               depth: FloatArray, gray: Mat, descriptors: Mat): Boolean {
        val candidate = rebuildCandidate
        if (candidate != null && frame.capturedAt - candidate.capturedAt in 1..PHONE_REBUILD_PAIR_MAX_GAP_MS &&
            candidate.descriptors.rows() >= MIN_FEATURES && descriptors.rows() >= MIN_FEATURES) {
            val matching = matchKeypoints(candidate, descriptors)
            if (matching.size >= MIN_FEATURES) {
                val points = matching.map { candidate.descriptorPoints[it.queryIdx] }.toTypedArray()
                val observedPixels = matching.map { descriptorPixels[it.trainIdx] }.toTypedArray()
                if (fit(candidate, points, observedPixels, focal, frame.capturedAt, candidate.pose) != null) {
                    return true
                }
            }
        }
        rebuildCandidate?.release()
        rebuildCandidate = if (descriptors.rows() >= MIN_FEATURES) {
            Anchor(frame.capturedAt, gray.clone(), MatOfPoint2f(*pixels), depthPoints(pixels, depth),
                GlassesPose.origin(generation), descriptors.clone(), depthPoints(descriptorPixels, depth),
                frame.cameraToInertial)
        } else null
        return false
    }

    private fun spansImage(points: Array<Point>): Boolean =
        points.maxOf { it.x } - points.minOf { it.x } >= WIDTH / 5 &&
            points.maxOf { it.y } - points.minOf { it.y } >= HEIGHT / 6

    private fun retainKeyframe(candidate: Anchor) {
        val pose = candidate.pose
        val hasSimilarView = keyframes.any { saved ->
            val other = saved.pose
            val distanceSquared = pose.position.indices.sumOf {
                val delta = pose.position[it] - other.position[it]
                delta * delta
            }
            val alignment = pose.rotation[2] * other.rotation[2] +
                pose.rotation[5] * other.rotation[5] + pose.rotation[8] * other.rotation[8]
            distanceSquared < 0.45 * 0.45 && alignment > 0.966
        }
        if (candidate.descriptors.empty() || hasSimilarView) {
            candidate.release()
            return
        }
        keyframes.add(candidate)
        if (keyframes.size > MAX_KEYFRAMES) keyframes.removeAt(1).release()
    }

    private fun depthPoints(pixels: Array<Point>, depth: FloatArray): Array<Point3> {
        if (pixels.isEmpty()) return emptyArray()
        val rays = undistort(pixels, focal)
        return Array(pixels.size) { i ->
            val pixel = pixels[i]
            val x = pixel.x.roundToInt().coerceIn(0, WIDTH - 1)
            val y = pixel.y.roundToInt().coerceIn(0, HEIGHT - 1)
            val z = depth[y * WIDTH + x].toDouble()
            Point3(rays[i].x * z, rays[i].y * z, z)
        }
    }

    private fun recover(gray: Mat, focalPx: Float, capturedAt: Long,
                        cameraToInertial: FloatArray?): GlassesPose? {
        val empty = Mat()
        val keypoints = MatOfKeyPoint()
        val descriptors = Mat()
        try {
            orb.detectAndCompute(gray, empty, keypoints, descriptors)
            if (descriptors.rows() < matchMinimum) return null
            val pixels = keypoints.toArray().map { it.pt }
            return (anchors.asReversed() + keyframes.asReversed())
                .filter { it.descriptors.rows() >= matchMinimum && overlapsAttitude(it.cameraToInertial, cameraToInertial) }
                .map { it to matchKeypoints(it, descriptors) }
                .filter { (_, matches) -> matches.size >= matchMinimum }
                .sortedByDescending { (_, matches) -> matches.size }
                .firstNotNullOfOrNull { (anchor, matches) ->
                    fitAndTrack(anchor, gray, matches.map { anchor.descriptorPoints[it.queryIdx] }.toTypedArray(),
                        matches.map { pixels[it.trainIdx] }.toTypedArray(), focalPx, capturedAt, cameraToInertial)
                }
        } finally {
            empty.release()
            keypoints.release()
            descriptors.release()
        }
    }

    private fun overlapsAttitude(reference: FloatArray?, current: FloatArray?): Boolean {
        if (reference == null || current == null) return true
        // Forward vectors more than about 99 degrees apart share little image area.
        return reference[2] * current[2] + reference[5] * current[5] + reference[8] * current[8] >= -0.15f
    }

    private fun matchKeypoints(anchor: Anchor, descriptors: Mat): List<DMatch> {
        val matches = ArrayList<MatOfDMatch>()
        try {
            matcher.knnMatch(anchor.descriptors, descriptors, matches, 2)
            return matches.mapNotNull { neighbors ->
                val pair = neighbors.toArray()
                if (pair.size == 2 && pair[0].distance < 0.75f * pair[1].distance &&
                    anchor.descriptorPoints[pair[0].queryIdx].z in 0.25..maxDepth) pair[0] else null
            }.sortedBy { it.distance }.distinctBy { it.trainIdx }
        } finally {
            matches.forEach(MatOfDMatch::release)
        }
    }

    private fun estimate(anchor: Anchor, gray: Mat, focalPx: Float, capturedAt: Long,
                         cameraToInertial: FloatArray?): GlassesPose? {
        val forward = MatOfPoint2f()
        val backward = MatOfPoint2f()
        val status = MatOfByte()
        val reverseStatus = MatOfByte()
        val error = MatOfFloat()
        try {
            val window = Size(21.0, 21.0)
            val criteria = TermCriteria(TermCriteria.COUNT or TermCriteria.EPS, 24, 0.02)
            val guesses = inertialFlow(anchor, cameraToInertial)
            if (guesses != null) forward.fromArray(*guesses)
            Video.calcOpticalFlowPyrLK(anchor.image, gray, anchor.pixels, forward,
                status, error, window, 3, criteria, if (guesses != null) Video.OPTFLOW_USE_INITIAL_FLOW else 0)
            val first = status.toArray()
            if (first.count { it != 0.toByte() } < matchMinimum) return null
            if (guesses != null) anchor.pixels.copyTo(backward)
            Video.calcOpticalFlowPyrLK(gray, anchor.image, forward, backward,
                reverseStatus, error, window, 3, criteria, if (guesses != null) Video.OPTFLOW_USE_INITIAL_FLOW else 0)
            val reverse = reverseStatus.toArray()
            val original = anchor.pixels.toArray()
            val moved = forward.toArray()
            val restored = backward.toArray()
            val valid = original.indices.filter { i ->
                first[i] != 0.toByte() && reverse[i] != 0.toByte() &&
                    anchor.points[i].z in 0.25..maxDepth &&
                    moved[i].x in 2.0..(WIDTH - 3.0) && moved[i].y in 2.0..(HEIGHT - 3.0) &&
                    hypot(original[i].x - restored[i].x, original[i].y - restored[i].y) <= 1.25
            }
            if (valid.size < matchMinimum) return null
            return fitAndTrack(anchor, gray, valid.map { anchor.points[it] }.toTypedArray(),
                valid.map { moved[it] }.toTypedArray(), focalPx, capturedAt, cameraToInertial)
        } finally {
            forward.release()
            backward.release()
            status.release()
            reverseStatus.release()
            error.release()
        }
    }

    /** Predict feature positions using the phone's capture-time attitude. PnP still requires visual matches. */
    private fun inertialFlow(anchor: Anchor, currentCameraToInertial: FloatArray?): Array<Point>? {
        val intrinsics = cameraIntrinsics ?: return null
        val mapFromCurrent = inertialRotation(anchor, currentCameraToInertial) ?: return null
        val previousPosition = lastPosition?.position ?: anchor.pose.position
        val original = anchor.pixels.toArray()
        return Array(anchor.points.size) { index ->
            val point = anchor.points[index]
            val delta = DoubleArray(3) { row ->
                val base = row * 3
                anchor.pose.rotation[base] * point.x + anchor.pose.rotation[base + 1] * point.y +
                    anchor.pose.rotation[base + 2] * point.z + anchor.pose.position[row] - previousPosition[row]
            }
            val x = mapFromCurrent[0] * delta[0] + mapFromCurrent[3] * delta[1] + mapFromCurrent[6] * delta[2]
            val y = mapFromCurrent[1] * delta[0] + mapFromCurrent[4] * delta[1] + mapFromCurrent[7] * delta[2]
            val z = mapFromCurrent[2] * delta[0] + mapFromCurrent[5] * delta[1] + mapFromCurrent[8] * delta[2]
            if (z <= 0.10 || !z.isFinite()) original[index]
            else Point((intrinsics[0] * x / z + intrinsics[2]).coerceIn(0.0, WIDTH - 1.0),
                (intrinsics[4] * y / z + intrinsics[5]).coerceIn(0.0, HEIGHT - 1.0))
        }
    }

    private fun inertialRotation(anchor: Anchor, currentCameraToInertial: FloatArray?): DoubleArray? {
        val reference = anchor.cameraToInertial ?: return null
        val current = currentCameraToInertial ?: return null
        val anchorFromCurrent = DoubleArray(9) { i ->
            val row = i / 3
            val col = i % 3
            (0..2).sumOf { axis -> reference[axis * 3 + row].toDouble() * current[axis * 3 + col] }
        }
        return DoubleArray(9) { i ->
            val row = i / 3
            val col = i % 3
            (0..2).sumOf { axis -> anchor.pose.rotation[row * 3 + axis] * anchorFromCurrent[axis * 3 + col] }
        }
    }

    private fun fitAndTrack(anchor: Anchor, gray: Mat, points: Array<Point3>, pixels: Array<Point>,
                            focalPx: Float, capturedAt: Long, cameraToInertial: FloatArray?): GlassesPose? {
        val result = (if (points.size >= MIN_FEATURES) fit(anchor, points, pixels, focalPx, capturedAt) else null)
            ?: fitWithImu(anchor, points, pixels, capturedAt, cameraToInertial)
            ?: return null
        // Fill the gaps between depth frames with the same metric landmarks.
        val next = Anchor(capturedAt, gray.clone(),
            MatOfPoint2f(*result.inliers.map { pixels[it] }.toTypedArray()),
            result.inliers.map { points[it] }.toTypedArray(), anchor.pose, Mat(), emptyArray(), anchor.cameraToInertial)
        flowAnchor?.release()
        flowAnchor = next
        return result.pose
    }

    private fun fitWithImu(anchor: Anchor, points: Array<Point3>, pixels: Array<Point>,
                           capturedAt: Long, attitude: FloatArray?): PoseFit? {
        val intrinsics = cameraIntrinsics ?: return null
        // An old keyframe's IMU yaw can drift. Its visual PnP solution still runs first.
        if (capturedAt - anchor.capturedAt > 12_000L) return null
        val rotation = inertialRotation(anchor, attitude) ?: return null
        val match = Array(points.size) { i ->
            val point = points[i]
            val world = DoubleArray(3) { row ->
                val r = row * 3
                anchor.pose.rotation[r] * point.x + anchor.pose.rotation[r + 1] * point.y +
                    anchor.pose.rotation[r + 2] * point.z
            }
            val x = rotation[0] * world[0] + rotation[3] * world[1] + rotation[6] * world[2]
            val y = rotation[1] * world[0] + rotation[4] * world[1] + rotation[7] * world[2]
            val z = rotation[2] * world[0] + rotation[5] * world[1] + rotation[8] * world[2]
            InertialTranslation.Match(x, y, z, (pixels[i].x - intrinsics[2]) / intrinsics[0],
                (pixels[i].y - intrinsics[5]) / intrinsics[4])
        }
        val fit = InertialTranslation.fit(match, intrinsics[0], intrinsics[4], MIN_INERTIAL_FEATURES)
            ?: return null
        val matched = fit.inliers.map { pixels[it] }
        if (matched.maxOf { it.x } - matched.minOf { it.x } < intrinsics[0] * 0.22 ||
            matched.maxOf { it.y } - matched.minOf { it.y } < intrinsics[4] * 0.17) return null
        val position = DoubleArray(3) { row ->
            val r = row * 3
            anchor.pose.position[row] - rotation[r] * fit.x - rotation[r + 1] * fit.y - rotation[r + 2] * fit.z
        }
        if (!plausiblePosition(lastPosition ?: anchor.pose, position, capturedAt)) return null
        if (capturedAt - lastValidAt >= 200L) {
            Log.i(TAG, "visual_recovery_with_imu generation=$generation gap_ms=${capturedAt - lastValidAt} inliers=${fit.inliers.size}")
        }
        return PoseFit(GlassesPose(generation, rotation, position, fit.inliers.size), fit.inliers)
    }

    private fun plausiblePosition(previous: GlassesPose, position: DoubleArray, capturedAt: Long): Boolean {
        if (position.any { !it.isFinite() }) return false
        val jump = position.indices.sumOf { abs(position[it] - previous.position[it]) }
        val elapsed = ((capturedAt - lastValidAt) / 1000.0).coerceIn(0.0, 0.6)
        return jump <= 0.25 + 3.0 * elapsed
    }

    private fun fit(anchor: Anchor, points: Array<Point3>, pixels: Array<Point>,
                    focalPx: Float, capturedAt: Long, previous: GlassesPose = lastPosition ?: anchor.pose): PoseFit? {
        val objectPoints = MatOfPoint3f(*points)
        val imagePoints = MatOfPoint2f(*pixels)
        val camera = matrix(focalPx)
        val distortion = distortion()
        val rotationVector = Mat()
        val translationVector = Mat()
        val rotationMatrix = Mat()
        val inliers = Mat()
        try {
            if (!Calib3d.solvePnPRansac(objectPoints, imagePoints, camera, distortion,
                    rotationVector, translationVector, false, 70, 2.5f, 0.99, inliers, Calib3d.SOLVEPNP_EPNP)) {
                return null
            }
            val count = inliers.rows()
            if (count < MIN_FEATURES || count * 5 < points.size * 2) return null
            val indices = IntArray(count)
            inliers.get(0, 0, indices)
            var left = WIDTH.toDouble()
            var right = 0.0
            var top = HEIGHT.toDouble()
            var bottom = 0.0
            for (index in indices) {
                left = minOf(left, pixels[index].x)
                right = maxOf(right, pixels[index].x)
                top = minOf(top, pixels[index].y)
                bottom = maxOf(bottom, pixels[index].y)
            }
            if (right - left < WIDTH / 5 || bottom - top < HEIGHT / 6) return null

            Calib3d.Rodrigues(rotationVector, rotationMatrix)
            val currentFromAnchor = DoubleArray(9)
            val translation = DoubleArray(3)
            rotationMatrix.get(0, 0, currentFromAnchor)
            translationVector.get(0, 0, translation)
            val rotation = DoubleArray(9)
            val position = anchor.pose.position.copyOf()
            for (row in 0..2) {
                for (column in 0..2) {
                    val index = row * 3 + column
                    for (k in 0..2) rotation[index] += anchor.pose.rotation[row * 3 + k] *
                        currentFromAnchor[column * 3 + k]
                    position[row] -= rotation[index] * translation[column]
                }
            }
            if (rotation.any { !it.isFinite() } || !plausiblePosition(previous, position, capturedAt)) return null
            return PoseFit(GlassesPose(generation, rotation, position, count), indices)
        } finally {
            objectPoints.release()
            imagePoints.release()
            camera.release()
            distortion.release()
            rotationVector.release()
            translationVector.release()
            rotationMatrix.release()
            inliers.release()
        }
    }

    private fun undistort(pixels: Array<Point>, focalPx: Float): Array<Point> {
        val input = MatOfPoint2f(*pixels)
        val output = MatOfPoint2f()
        val camera = matrix(focalPx)
        val distortion = distortion()
        try {
            Calib3d.undistortPoints(input, output, camera, distortion)
            return output.toArray()
        } finally {
            input.release()
            output.release()
            camera.release()
            distortion.release()
        }
    }

    private fun matrix(focalPx: Float) = Mat(3, 3, CvType.CV_64F).apply {
        put(0, 0, *(cameraIntrinsics ?: GlassesCamera.cameraMatrix(focalPx)))
    }

    private fun distortion() = MatOfDouble(*(if (cameraIntrinsics == null) GlassesCamera.distortion else DoubleArray(5)))

    private fun grayMat(bytes: ByteArray) = Mat(HEIGHT, WIDTH, CvType.CV_8UC1).apply { put(0, 0, bytes) }

    fun reset() {
        anchors.forEach(Anchor::release)
        anchors.clear()
        keyframes.forEach(Anchor::release)
        keyframes.clear()
        flowAnchor?.release()
        flowAnchor = null
        rebuildCandidate?.release()
        rebuildCandidate = null
        generation = if (cameraIntrinsics != null) nextPhoneGeneration() else generation + 1
        lastValidAt = -1L
        lastRecoveryAt = -RECOVERY_INTERVAL_MS
        lastPosition = null
        focal = Float.NaN
    }

    override fun close() = reset()
}
