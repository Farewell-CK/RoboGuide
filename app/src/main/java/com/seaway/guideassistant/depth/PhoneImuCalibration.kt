package com.seaway.guideassistant.depth

import android.util.Log
import com.elabrador.mobilenavigation.PhoneVisualInertialTracker.FixedExtrinsic
import java.io.File
import org.json.JSONObject
import kotlin.math.abs

/** Device-local calibration for the particular lens and image geometry used to measure it. */
internal class PhoneImuCalibration private constructor(
    private val cameraId: String,
    private val width: Int,
    private val intrinsics: FloatArray,
    private val extrinsic: FixedExtrinsic
) {
    fun forFrame(frame: PhoneNavigationCamera.Frame): FixedExtrinsic? {
        if (frame.cameraId != cameraId) return null
        val actual = frame.vinsImage.calibration
        // Changing the stream crop and scale preserves the lens-to-IMU transform.
        return extrinsic.takeIf { matches(actual) || frame.calibrationReference?.let(::matches) == true }
    }

    private fun matches(image: PhoneNavigationCamera.CalibrationImage): Boolean {
        return image.width == width && abs(image.fx - intrinsics[0]) < 0.1f &&
            abs(image.fy - intrinsics[1]) < 0.1f && abs(image.cx - intrinsics[2]) < 0.1f &&
            abs(image.cy - intrinsics[3]) < 0.1f
    }

    companion object {
        fun load(filesDir: File): PhoneImuCalibration? {
            val file = File(filesDir, "phone-camera-imu-calibration.json")
            if (!file.isFile) return null
            return try {
                val json = JSONObject(file.readText())
                val rotation = json.vector("imu_from_camera_rotation_row_major", 9)
                val translation = json.vector("imu_from_camera_translation_m", 3)
                PhoneImuCalibration(json.getString("camera_id"), json.getInt("width"),
                    json.vector("intrinsics_fx_fy_cx_cy", 4), FixedExtrinsic(rotation, translation))
            } catch (error: Exception) {
                Log.w("PhoneVins", "Could not read the device camera/IMU calibration", error)
                null
            }
        }

        private fun JSONObject.vector(key: String, size: Int): FloatArray {
            val values = getJSONArray(key)
            require(values.length() == size)
            return FloatArray(size) { values.getDouble(it).toFloat() }.also { values ->
                require(values.all(Float::isFinite))
            }
        }
    }
}
