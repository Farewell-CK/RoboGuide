package com.seaway.guideassistant.naviindoor.data
import com.seaway.guideassistant.naviindoor.core.*
/** Additive encoding in the existing text column; no database migration or vector change. */
object WaypointMetadata {
    private const val prefix = "navi-region-v1:"
    data class Value(val version: Int = 1, val description: String = "", val views: List<WaypointView>? = null)
    fun encode(point: Waypoint): String = if (point.views.isNullOrEmpty()) point.description
        else prefix + NaviJson.gson.toJson(Value(description = point.description, views = point.views))
    fun decode(text: String): Value {
        if (!text.startsWith(prefix)) return Value(description = text)
        val value = NaviJson.gson.fromJson(text.removePrefix(prefix), Value::class.java)
        require(value.version == 1 && value.views.orEmpty().size <= 3 && value.views.orEmpty().all {
            it.id.isNotBlank() && usableEmbedding(it.embedding) && it.heading.isFinite()
        }) { "参考区域视角资料无效，请重新加载或录制" }
        return value
    }
}
