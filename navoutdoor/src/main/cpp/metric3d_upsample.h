#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>

#if defined(__aarch64__)
#include <arm_neon.h>
#endif

namespace metric3d {
constexpr int kGridWidth = 112;
constexpr int kGridHeight = 84;
constexpr int kUpsample = 4;
constexpr int kNeighbors = 9;
constexpr int kGridSize = kGridWidth * kGridHeight;
constexpr int kSubpixels = kUpsample * kUpsample;
constexpr int kDepthSize = kGridSize * kSubpixels;

#if defined(__aarch64__)
// Softmax supplies non-positive inputs. Reduce to [-ln(2)/2, ln(2)/2] so a short
// polynomial is accurate, and rebuild the power of two in each lane.
inline float32x4_t expForSoftmax(float32x4_t difference) {
    const auto x = vmaxq_f32(difference, vdupq_n_f32(-80.0f));
    const auto power = vrndnq_f32(vmulq_n_f32(x, 1.44269504089f));
    const auto r = vfmsq_n_f32(x, power, 0.69314718056f);
    auto poly = vfmaq_n_f32(vdupq_n_f32(1.0f / 120.0f), r, 1.0f / 720.0f);
    poly = vfmaq_f32(vdupq_n_f32(1.0f / 24.0f), r, poly);
    poly = vfmaq_f32(vdupq_n_f32(1.0f / 6.0f), r, poly);
    poly = vfmaq_f32(vdupq_n_f32(0.5f), r, poly);
    poly = vfmaq_f32(vdupq_n_f32(1.0f), r, poly);
    poly = vfmaq_f32(vdupq_n_f32(1.0f), r, poly);
    const auto exponent = vshlq_n_s32(vaddq_s32(vcvtq_s32_f32(power), vdupq_n_s32(127)), 23);
    return vmulq_f32(poly, vreinterpretq_f32_s32(exponent));
}

inline void upsampleFour(const float* logits, const float* field, int x, int y, float* output) {
    constexpr int stride = kGridWidth * kUpsample;
    const int index = y * kGridWidth + x;
    float32x4_t depth[kNeighbors];
    for (int n = 0; n < kNeighbors; ++n) {
        const int neighborY = y + n / 3 - 1;
        depth[n] = neighborY >= 0 && neighborY < kGridHeight
                ? vld1q_f32(field + neighborY * kGridWidth + x + n % 3 - 1)
                : vdupq_n_f32(0.0f);
    }
    for (int row = 0; row < kUpsample; ++row) {
        float32x4x4_t interleaved;
        for (int col = 0; col < kUpsample; ++col) {
            const auto* pixel = logits + (row * kUpsample + col) * kGridSize + index;
            float32x4_t values[kNeighbors];
            auto largest = vdupq_n_f32(-INFINITY);
            for (int n = 0; n < kNeighbors; ++n) {
                values[n] = vld1q_f32(pixel + n * kSubpixels * kGridSize);
                largest = vmaxq_f32(largest, values[n]);
            }
            auto totalWeight = vdupq_n_f32(0.0f);
            auto weightedDepth = vdupq_n_f32(0.0f);
            for (int n = 0; n < kNeighbors; ++n) {
                const auto weight = expForSoftmax(vsubq_f32(values[n], largest));
                totalWeight = vaddq_f32(totalWeight, weight);
                weightedDepth = vfmaq_f32(weightedDepth, weight, depth[n]);
            }
            const auto meters = vfmaq_n_f32(vdupq_n_f32(200.0f), vdivq_f32(weightedDepth, totalWeight), 100.0f);
            interleaved.val[col] = vminq_f32(vmaxq_f32(meters, vdupq_n_f32(0.1f)), vdupq_n_f32(200.0f));
        }
        vst4q_f32(output + (y * kUpsample + row) * stride + x * kUpsample, interleaved);
    }
}
#endif

inline void upsampleOne(const float* logits, const float* field, int x, int y, float* output) {
    const int coarse = y * kGridWidth + x;
    float depth[kNeighbors]{};
    for (int n = 0; n < kNeighbors; ++n) {
        const int neighborY = y + n / 3 - 1;
        const int neighborX = x + n % 3 - 1;
        if (neighborY >= 0 && neighborY < kGridHeight && neighborX >= 0 && neighborX < kGridWidth) {
            depth[n] = field[neighborY * kGridWidth + neighborX];
        }
    }
    for (int sub = 0; sub < kSubpixels; ++sub) {
        const float* pixelLogits = logits + sub * kGridSize + coarse;
        float values[kNeighbors];
        for (int n = 0; n < kNeighbors; ++n) values[n] = pixelLogits[n * kSubpixels * kGridSize];
        const float maxLogit = *std::max_element(values, values + kNeighbors);
        float totalWeight = 0.0f;
        float weightedDepth = 0.0f;
        for (int n = 0; n < kNeighbors; ++n) {
            const float weight = std::exp(values[n] - maxLogit);
            totalWeight += weight;
            weightedDepth += weight * depth[n];
        }
        const float meters = 200.0f + 100.0f * weightedDepth / totalWeight;
        const int row = y * kUpsample + sub / kUpsample;
        const int col = x * kUpsample + sub % kUpsample;
        output[row * kGridWidth * kUpsample + col] = std::clamp(meters, 0.1f, 200.0f);
    }
}

// Depth channel of the known Metric3D ONNX tail.
inline void upsampleDepth(const float* logits, const float* field, float* output) {
    for (int y = 0; y < kGridHeight; ++y) {
        int x = 0;
#if defined(__aarch64__)
        upsampleOne(logits, field, x++, y, output);
        for (; x + 4 < kGridWidth; x += 4) upsampleFour(logits, field, x, y, output);
#endif
        for (; x < kGridWidth; ++x) upsampleOne(logits, field, x, y, output);
    }
}
}  // namespace metric3d
