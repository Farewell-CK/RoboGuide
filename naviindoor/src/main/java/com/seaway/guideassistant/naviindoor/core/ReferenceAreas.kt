package com.seaway.guideassistant.naviindoor.core

import kotlin.math.abs

/** Merge nearby redundant captures into small regions; distinct corners and endpoints remain explicit. */
fun referenceAreas(path: IndoorPath): IndoorPath {
    val points = inferTurns(path.waypoints)
    val kept = mutableListOf(points.first())
    for (i in 1..points.lastIndex) {
        val point = points[i]
        val previous = kept.last()
        val gap = recordedDistance(points, previous.sequence, i)
        val critical = point.decision || previous.decision || point.turn != Turn.straight || previous.turn != Turn.straight || i == points.lastIndex || i == points.size / 2 ||
            points.getOrNull(i + 1)?.decision == true || points.getOrNull(i + 1)?.turn?.let { it != Turn.straight } == true
        val merge = !critical && gap != null && gap <= 2.0 &&
            previous.views.orEmpty().size + point.views.orEmpty().size < 3 &&
            abs(relativeHeading(previous.heading, point.heading)) < 12 && cosine(previous.embedding, point.embedding) >= .96
        if (merge) kept[kept.lastIndex] = previous.copy(views = previous.views.orEmpty() +
            WaypointView(point.id, point.embedding, point.heading) + point.views.orEmpty())
        else kept.add(point)
    }
    return path.copy(waypoints = kept.mapIndexed { i, point -> point.copy(sequence = i,
        distanceFromPrevious = if (i == 0) null else recordedDistance(points, kept[i - 1].sequence, point.sequence)) })
}
