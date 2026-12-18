package com.elabrador.mobilenavigation

/** Native VINS uses a gravity-aligned world: X/Y are horizontal and Z is up.
 * The RGB-D mapper's optical-map axis conversion must not be applied to walking distances.
 */
object PhoneVioCoordinates {
    data class Position(val x: Double, val y: Double, val z: Double,
                        val forwardX: Double, val forwardY: Double)

    fun fromCameraToWorld(matrix: FloatArray): Position? {
        if (matrix.size != 16 || matrix.any { !it.isFinite() }) return null
        return Position(matrix[3].toDouble(), matrix[7].toDouble(), matrix[11].toDouble(),
            matrix[2].toDouble(), matrix[6].toDouble())
    }
}
