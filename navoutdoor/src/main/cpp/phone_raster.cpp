#include <jni.h>
#include <algorithm>
#include <cstdint>

namespace {
constexpr int width = 448, height = 336;
struct Plane {
    const uint8_t* bytes;
    int stride, step;
    jlong size;
    bool valid(int row, int col) const {
        const int64_t last = int64_t(row)*stride + int64_t(col)*step;
        return bytes && stride > 0 && step > 0 && last >= 0 && last < size && last <= INT32_MAX;
    }
};
struct Raster {
    jint rows[width], cols[height];
    int count, left, lastRow, lastCol;
    bool read(JNIEnv* e, jintArray r, jintArray c, int origin) {
        count = e->GetArrayLength(r);
        left = origin;
        if (count <= 0 || count > width || left < 0 || left > width-count ||
                e->GetArrayLength(c) != height) return false;
        e->GetIntArrayRegion(r, 0, count, rows);
        e->GetIntArrayRegion(c, 0, height, cols);
        if (e->ExceptionCheck()) return false;
        auto a = std::minmax_element(rows, rows + count);
        auto b = std::minmax_element(cols, cols + height);
        lastRow = *a.second;
        lastCol = *b.second;
        return *a.first >= 0 && *b.first >= 0;
    }
};
}

extern "C" JNIEXPORT jboolean JNICALL
Java_com_seaway_guideassistant_depth_PhoneRasterSampler_sample(
        JNIEnv* e, jobject, jobject yy, jint ys, jint yp, jobject uu, jint us, jint up,
        jobject vv, jint vs, jint vp, jintArray rr, jintArray rc, jint rl,
        jintArray gr, jintArray gc, jint gl, jintArray colors, jbyteArray gray) {
    auto plane = [e](jobject value, int stride, int step) {
        return Plane{static_cast<const uint8_t*>(e->GetDirectBufferAddress(value)),
                     stride, step, e->GetDirectBufferCapacity(value)};
    };
    const Plane y = plane(yy,ys,yp), u = plane(uu,us,up), v = plane(vv,vs,vp);
    Raster rgb, mono;
    if (!rgb.read(e,rr,rc,rl) || !mono.read(e,gr,gc,gl) ||
            e->GetArrayLength(colors)!=width*height || e->GetArrayLength(gray)!=mono.count*height ||
            !y.valid(rgb.lastRow, rgb.lastCol) || !y.valid(mono.lastRow, mono.lastCol) ||
            !u.valid(rgb.lastRow/2, rgb.lastCol/2) || !v.valid(rgb.lastRow/2, rgb.lastCol/2)) return false;
    // No JNI calls while the output is pinned. Check all bounds before the first write.
    auto* out = static_cast<jint*>(e->GetPrimitiveArrayCritical(colors, nullptr));
    if (!out) return false;
    for (int i=0; i<height; ++i) {
        const int col = rgb.cols[i];
        const auto* py = y.bytes + col*y.step;
        const auto* pu = u.bytes + col/2*u.step;
        const auto* pv = v.bytes + col/2*v.step;
        for (int j=0; j<rgb.count; ++j) {
            const int row = rgb.rows[j];
            const int lum = std::max(0, py[row*y.stride]-16)*298;
            const int b = pu[(row/2)*u.stride]-128, r = pv[(row/2)*v.stride]-128;
            const auto channel = [](int z){return std::clamp((z+128)>>8,0,255);};
            out[i*width+rgb.left+j] = 0xff000000u | (channel(lum+409*r)<<16) |
                    (channel(lum-100*b-208*r)<<8) | channel(lum+516*b);
        }
    }
    e->ReleasePrimitiveArrayCritical(colors, out, 0);
    auto* dst = static_cast<uint8_t*>(e->GetPrimitiveArrayCritical(gray, nullptr));
    if (!dst) return false;
    for (int i=0; i<height; ++i) {
        const auto* py = y.bytes + mono.cols[i]*y.step;
        for (int j=0; j<mono.count; ++j)
            dst[i*mono.count+j] = py[mono.rows[j]*y.stride];
    }
    e->ReleasePrimitiveArrayCritical(gray, dst, 0);
    return true;
}
