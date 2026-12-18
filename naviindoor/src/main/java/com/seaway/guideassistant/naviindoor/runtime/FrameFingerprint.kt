package com.seaway.guideassistant.naviindoor.runtime
import android.graphics.Bitmap
import android.graphics.BitmapFactory
fun frameFingerprint(bytes: ByteArray): List<Double> {
    val original = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: error("无法读取采集画面")
    val small = Bitmap.createScaledBitmap(original, 16, 12, true)
    return try {
        val pixels = IntArray(192); small.getPixels(pixels, 0, 16, 0, 0, 16, 12)
        pixels.map { (.299 * (it shr 16 and 255) + .587 * (it shr 8 and 255) + .114 * (it and 255)) / 255.0 }
    } finally { if (small !== original) small.recycle(); original.recycle() }
}
