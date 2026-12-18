package com.seaway.guideassistant.naviindoor.runtime

import android.content.Context
import android.graphics.BitmapFactory
import android.view.View
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView

/** Frozen camera request and its actual reference; the live preview continues separately. */
class MatchComparison(context: Context, dark: Boolean = false) : LinearLayout(context) {
    private val caption = TextView(context)
    private val current = ImageView(context)
    private val reference = ImageView(context)
    init {
        caption.setTextColor(if (dark) android.graphics.Color.WHITE else android.graphics.Color.BLACK)
        orientation = VERTICAL; visibility = View.GONE
        addView(caption, LayoutParams(-1, -2))
        val titles = LinearLayout(context)
        for (text in listOf("当前画面", "参考画面")) titles.addView(TextView(context).apply { this.text = text; setTextColor(if (dark) android.graphics.Color.WHITE else android.graphics.Color.BLACK) }, LayoutParams(0, -2, 1f))
        addView(titles)
        val row = LinearLayout(context)
        val height = (170 * resources.displayMetrics.density).toInt()
        for (image in listOf(current, reference)) {
            image.scaleType = ImageView.ScaleType.FIT_CENTER
            row.addView(image, LayoutParams(0, height, 1f))
        }
        addView(row)
    }
    fun show(bytes: ByteArray?, referenceBytes: ByteArray?, text: String) {
        if (visibility != View.VISIBLE) return
        caption.text = text + if (referenceBytes == null) "\n此参考点没有保留图片，可重新录制补齐。" else ""
        fun load(image: ImageView, data: ByteArray?) {
            if (data == null) { image.setImageDrawable(null); return }
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(data, 0, data.size, bounds)
            val options = BitmapFactory.Options().apply {
                inSampleSize = generateSequence(1) { it * 2 }.first { maxOf(bounds.outWidth, bounds.outHeight) / it <= 720 }
            }
            image.setImageBitmap(BitmapFactory.decodeByteArray(data, 0, data.size, options))
        }
        load(current, bytes); load(reference, referenceBytes)
    }
    fun clear() { current.setImageDrawable(null); reference.setImageDrawable(null); caption.text = "" }
}
