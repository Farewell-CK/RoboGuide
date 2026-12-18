package com.seaway.guideassistant.naviindoor.runtime

import android.graphics.BitmapFactory
import com.seaway.guideassistant.naviindoor.core.*
import org.opencv.android.OpenCVLoader
import org.opencv.android.Utils
import org.opencv.calib3d.Calib3d
import org.opencv.core.*
import org.opencv.features2d.BFMatcher
import org.opencv.features2d.ORB
import org.opencv.imgproc.Imgproc
import java.util.LinkedHashMap

/** Real visible pixels only. Filled person regions never contribute local keypoints. Worker-thread owned. */
class LocalGeometryVerifier : GeometryMatcher {
    data class Reference(val id: String, val image: ByteArray, val mask: ByteArray?)
    private data class Features(val points: Array<KeyPoint>, val descriptors: Mat, val width: Int, val height: Int) {
        fun close() = descriptors.release()
    }
    private val available = runCatching { OpenCVLoader.initLocal() }.getOrDefault(false)
    private val orb by lazy { ORB.create(1800).apply { setFastThreshold(12) } }
    private val matcher by lazy { BFMatcher.create(Core.NORM_HAMMING, false) }
    private val cache = LinkedHashMap<String, Features>(32, .75f, true)
    private val unreadable = mutableSetOf<String>()
    override fun isPrepared(id: String) = cache.containsKey(id) || id in unreadable
    private fun referenceFeatures(ref: Reference): Features? {
        if (ref.id in unreadable) return null
        return cache[ref.id] ?: features(ref.image, ref.mask)?.also {
            cache[ref.id] = it
            if (cache.size > 32) { val first = cache.entries.iterator(); val old = first.next(); old.value.close(); first.remove() }
        } ?: run { unreadable.add(ref.id); null }
    }
    override fun prepare(references: List<Reference>) {
        check(available) { "手机局部特征核验初始化失败，请重新打开导航" }
        references.forEach { referenceFeatures(it) }
    }
    private fun features(bytes: ByteArray, excluded: ByteArray?): Features? {
        val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
        val rgb = Mat(); val gray = Mat(); val small = Mat(); val mask = Mat(); val keys = MatOfKeyPoint(); val descriptors = Mat()
        try {
            Utils.bitmapToMat(bitmap, rgb); Imgproc.cvtColor(rgb, gray, Imgproc.COLOR_RGBA2GRAY)
            val scale = minOf(1.0, 720.0 / maxOf(gray.cols(), gray.rows()))
            Imgproc.resize(gray, small, Size(gray.cols() * scale, gray.rows() * scale))
            if (excluded != null) {
                val maskBitmap = BitmapFactory.decodeByteArray(excluded, 0, excluded.size) ?: return null
                val rgba = Mat(); val single = Mat()
                try {
                    Utils.bitmapToMat(maskBitmap, rgba); Imgproc.cvtColor(rgba, single, Imgproc.COLOR_RGBA2GRAY)
                    Imgproc.resize(single, mask, small.size(), 0.0, 0.0, Imgproc.INTER_NEAREST)
                    val kernel = Imgproc.getStructuringElement(Imgproc.MORPH_ELLIPSE, Size(9.0, 9.0))
                    try { Imgproc.dilate(mask, mask, kernel) } finally { kernel.release() }
                    Core.bitwise_not(mask, mask)
                } finally { rgba.release(); single.release(); maskBitmap.recycle() }
            }
            orb.detectAndCompute(small, mask, keys, descriptors)
            return Features(keys.toArray(), descriptors.clone(), small.cols(), small.rows())
        } finally {
            bitmap.recycle(); rgb.release(); gray.release(); small.release(); mask.release(); keys.release(); descriptors.release()
        }
    }
    override fun verify(image: ByteArray, mask: ByteArray?, references: List<Reference>): Map<String, GeometryEvidence> {
        check(available) { "手机局部特征核验初始化失败，请重新打开导航" }
        val current = features(image, mask) ?: return emptyMap()
        try {
            return references.associate { ref ->
                val reference = referenceFeatures(ref)
                ref.id to (reference?.let { compare(it, current, ref.id) } ?: GeometryEvidence(GeometryState.insufficient, referenceId = ref.id))
            }
        } finally { current.close() }
    }
    private fun compare(reference: Features, current: Features, id: String): GeometryEvidence {
        if (reference.descriptors.rows() < 16 || current.descriptors.rows() < 16)
            return GeometryEvidence(GeometryState.insufficient, referenceId = id)
        val forward = ArrayList<MatOfDMatch>(); val reverse = ArrayList<MatOfDMatch>()
        val source = MatOfPoint2f(); val destination = MatOfPoint2f(); val inlierMask = Mat()
        var transform: Mat? = null
        try {
            matcher.knnMatch(reference.descriptors, current.descriptors, forward, 2)
            matcher.knnMatch(current.descriptors, reference.descriptors, reverse, 2)
            val reciprocal = reverse.mapNotNull { row -> row.toArray().takeIf { it.size == 2 && it[0].distance < .75 * it[1].distance }?.get(0) }
                .associate { it.queryIdx to it.trainIdx }
            val matches = forward.mapNotNull { row -> row.toArray().takeIf { it.size == 2 && it[0].distance < .75 * it[1].distance }?.get(0) }
                .filter { reciprocal[it.trainIdx] == it.queryIdx }
            if (matches.size < 6) return GeometryEvidence(GeometryState.insufficient, matches.size, referenceId = id)
            source.fromList(matches.map { reference.points[it.queryIdx].pt }); destination.fromList(matches.map { current.points[it.trainIdx].pt })
            transform = Calib3d.findHomography(source, destination, Calib3d.RANSAC, 3.5, inlierMask, 2000, .995)
            val coefficients = DoubleArray(9)
            if (!transform.empty()) transform.get(0, 0, coefficients)
            if (transform.empty() || coefficients.any { !it.isFinite() } || kotlin.math.abs(coefficients[8]) < 1e-8) return GeometryEvidence(GeometryState.rejected, matches.size, referenceId = id)
            val flags = ByteArray(matches.size); inlierMask.get(0, 0, flags)
            val inliers = matches.indices.filter { flags[it].toInt() != 0 }
            fun coverage(features: Features, points: List<Point>): Pair<Double, Int> {
                if (points.isEmpty()) return 0.0 to 0
                val area = (points.maxOf { it.x } - points.minOf { it.x }) * (points.maxOf { it.y } - points.minOf { it.y }) / (features.width * features.height)
                val cells = points.map { ((it.x / features.width * 3).toInt().coerceIn(0, 2)) + 3 * ((it.y / features.height * 3).toInt().coerceIn(0, 2)) }.toSet().size
                return area to cells
            }
            val a = coverage(reference, inliers.map { reference.points[matches[it].queryIdx].pt })
            val b = coverage(current, inliers.map { current.points[matches[it].trainIdx].pt })
            val evidence = GeometryEvidence(GeometryState.verified, matches.size, inliers.size, minOf(a.first, b.first), minOf(a.second, b.second), id)
            return when {
                evidence.reliable -> evidence
                evidence.copy(state = GeometryState.insufficient).adjacentSupport -> evidence.copy(state = GeometryState.insufficient)
                else -> evidence.copy(state = GeometryState.rejected)
            }
        } finally {
            forward.forEach { it.release() }; reverse.forEach { it.release() }; source.release(); destination.release(); inlierMask.release(); transform?.release()
        }
    }
    override fun close() { cache.values.forEach { it.close() }; cache.clear(); unreadable.clear(); if (available) { orb.clear(); matcher.clear() } }
}
