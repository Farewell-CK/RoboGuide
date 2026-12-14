#include <jni.h>
#include <cmath>
#include <type_traits>

// These arrays are owned by the calling map worker. The input range and buffer
// dimensions are checked by PhoneMapGeometry before entering this private JNI.
namespace {
template<class T, class Array> struct Buffer {
    JNIEnv* env;
    Array array;
    T* data;
    jint mode;
    Buffer(JNIEnv* e, Array a, bool output = false)
        : env(e), array(a), data(nullptr), mode(output ? 0 : JNI_ABORT) {
        if (!a || e->ExceptionCheck()) return;
        if constexpr (std::is_same_v<T, jint>) data = e->GetIntArrayElements(a, nullptr);
        else data = e->GetFloatArrayElements(a, nullptr);
    }
    ~Buffer() {
        if (!data) return;
        if constexpr (std::is_same_v<T, jint>) env->ReleaseIntArrayElements(array, data, mode);
        else env->ReleaseFloatArrayElements(array, data, mode);
    }
};
using Floats = Buffer<jfloat,jfloatArray>;
using Ints = Buffer<jint,jintArray>;
}

extern "C" JNIEXPORT jlong JNICALL
Java_com_elabrador_mobilenavigation_PhoneMapGeometry_project(
        JNIEnv* env, jclass, jfloatArray depth, jint dw, jint dh, jfloat fx, jfloat fy,
        jfloat cx, jfloat cy, jintArray mask, jfloatArray confidence, jint width, jint height,
        jintArray palette, jfloatArray xyz, jintArray rgb, jfloatArray conf, jfloatArray fit) {
    const int classes = env->GetArrayLength(palette);
    Floats z(env, depth), score(env, confidence), points(env, xyz, true),
            weights(env, conf, true), ground(env, fit, true);
    Ints labels(env, mask), colors(env, palette), values(env, rgb, true);
    if (env->ExceptionCheck()) return 0;
    int n = 0, k = 0;
    for (int y = 0; fit && y < dh; ++y) {
        const float ry = (y - cy) / fy;
        for (int x = 0; x < dw; ++x) {
            const float d = z.data[y * dw + x];
            if (!(d > .1f && d < 10.f)) continue;
            ground.data[k++] = (x - cx) / fx * d;
            ground.data[k++] = ry * d;
            ground.data[k++] = d;
        }
    }
    for (int r = 0; r < height; ++r) {
        const int y = r * dh / height;
        const float ry = (y - cy) / fy;
        for (int q = 0; q < width; ++q) {
            const int x = q * dw / width, i = r * width + q, label = labels.data[i];
            const float raw = z.data[y * dw + x];
            if (!(raw >= .25f && raw <= 10.f) || label < 0 || label >= classes) continue;
            // Same millimetre rounding as GlassesCamera, then RealSense NONE deprojection.
            const float d = std::round(raw * 1000.f) * .001f;
            const float px = (x - cx) / fx * d, py = ry * d;
            if (!std::isfinite(px) || !std::isfinite(py)) continue;
            points.data[3*n] = px;
            points.data[3*n+1] = py;
            points.data[3*n+2] = d;
            values.data[n] = colors.data[label];
            weights.data[n++] = score.data[i];
        }
    }
    return (static_cast<jlong>(k) << 32) | n;
}

extern "C" JNIEXPORT jintArray JNICALL
Java_com_elabrador_mobilenavigation_PhoneMapGeometry_countInliers(
        JNIEnv* env, jclass, jfloatArray fit, jdoubleArray planes, jdouble threshold) {
    const int size = env->GetArrayLength(fit), trials = env->GetArrayLength(planes) / 4;
    if (size % 3 || trials < 1 || trials > 64) return nullptr;
    double coefficients[64*4];
    jint counts[64] = {};
    env->GetDoubleArrayRegion(planes, 0, trials*4, coefficients);
    Floats points(env, fit);
    if (env->ExceptionCheck()) return nullptr;
    for (int t = 0; t < trials; ++t) {
        const double* plane = coefficients + t*4;
        const double x = plane[0], y = plane[1], z = plane[2], offset = plane[3];
        int count = 0;
        for (int i = 0; i < size; i += 3) {
            const float* p = points.data + i;
            count += std::abs(x*p[0] + y*p[1] + z*p[2] + offset) < threshold;
        }
        counts[t] = count;
    }
    jintArray result = env->NewIntArray(trials);
    if (result) env->SetIntArrayRegion(result, 0, trials, counts);
    return result;
}

// Same evaluation order as SourceGroundConfidence.applyPlane. The translation
// unit disables contraction so rounding at the strict 10 cm boundary is stable.
extern "C" JNIEXPORT jint JNICALL
Java_com_elabrador_mobilenavigation_PhoneMapGeometry_weightFloor(
        JNIEnv* env, jclass, jfloatArray xyz, jintArray labels, jfloatArray confidence,
        jintArray walkable, jdouble nx, jdouble ny, jdouble nz, jdouble offset, jdouble threshold) {
    const int n = env->GetArrayLength(labels);
    if (env->GetArrayLength(xyz) != 3LL*n || env->GetArrayLength(confidence) != n ||
            env->GetArrayLength(walkable) != 3) return -1;
    jint allowed[3];
    env->GetIntArrayRegion(walkable, 0, 3, allowed);
    Floats points(env, xyz), weights(env, confidence, true);
    Ints colors(env, labels);
    if (env->ExceptionCheck()) return -1;
    int count = 0;
    for (int i=0; i<n; ++i) {
        const jint color = colors.data[i];
        if (color != allowed[0] && color != allowed[1] && color != allowed[2]) continue;
        const float* p = points.data + 3*i;
        if (p[2] > .1f && std::abs(nx*p[0] + ny*p[1] + nz*p[2] + offset) < threshold) {
            weights.data[i] *= 10.f;
            ++count;
        }
    }
    return count;
}

// PhoneDepthCalibration.kt, followed by the 6 m preview palette. Keep FP32
// intermediates and round the nonnegative channel values with ties upward.
extern "C" JNIEXPORT jboolean JNICALL
Java_com_elabrador_mobilenavigation_PhoneMapGeometry_renderDepth(
        JNIEnv* env, jclass, jfloatArray depth, jfloat scale, jintArray colors, jfloatArray metric) {
    const int n = env->GetArrayLength(depth);
    if (env->GetArrayLength(colors) != n || (metric && env->GetArrayLength(metric) != n)) return false;
    Floats src(env, depth), dst(env, metric, true);
    Ints argb(env, colors, true);
    if (env->ExceptionCheck()) return false;
    for (int i=0; i<n; ++i) {
        const float d = src.data[i] * scale;
        const float z = d <= 1.2f ? d : d <= 1.6f ? 1.2f + (d-1.2f)*1.5f :
                        d <= 4.f ? 1.8f + (d-1.6f)*2.05f : 6.72f + (d-4.f)*1.35f;
        if (!std::isfinite(z) || z <= 0.f) {
            argb.data[i] = 0xff000000;
            if (metric) dst.data[i] = NAN;
            continue;
        }
        if (metric) dst.data[i] = z;
        const float f = z < 6.f ? z/6.f : 1.f;
        const int red = static_cast<int>(std::round(255.f*(1.f-f)));
        const int green = static_cast<int>(std::round(225.f*(1.f-std::abs(2.f*f-1.f))));
        const int blue = static_cast<int>(std::round(255.f*f));
        argb.data[i] = 0xff000000 | (red << 16) | (green << 8) | blue;
    }
    return true;
}
