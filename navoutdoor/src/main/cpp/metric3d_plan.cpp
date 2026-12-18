#include "mdla_runtime.inc"
#include "metric3d_upsample.h"
#include <arm_neon.h>

namespace {
constexpr size_t kInputSize = 3 * 336 * 448;
constexpr size_t kWeightSize = 144 * 84 * 112;
constexpr size_t kFieldSize = 6 * 84 * 112;

class Metric3dPlan {
public:
    Metric3dPlan(const std::string& path, const std::string& cache) : cacheDir(cache) {
        Reader reader(path);
        if (reader.get<uint32_t>() != 0x4e414c50u) throw std::runtime_error("plan magic");
        const uint32_t version = reader.get<uint32_t>();
        if (version != 1) throw std::runtime_error("Metric3D requires plan v1");
        std::vector<bool> externalInput;
#include "swinl_parser.inc"
        if (subgraphs.size() != 32 || resultBuffers.size() != 2 ||
                !matches(0, {1, 3, 336, 448}) ||
                !matches(resultBuffers[0], {1, 144, 84, 112}) ||
                !matches(resultBuffers[1], {1, 6, 84, 112})) {
            throw std::runtime_error("unexpected Metric3D plan layout");
        }
        device = accelerator_device(executionOptions.target);
        models.resize(subgraphs.size());
        __android_log_print(ANDROID_LOG_INFO, "Metric3dNpu",
                "device=%s subgraphs=%zu cpu_fallback=false", executionOptions.target.c_str(), subgraphs.size());
    }

    void run(const float* input, float* weights, float* field) {
        buffers[0].resize(kInputSize * sizeof(_Float16));
        auto* target = reinterpret_cast<_Float16*>(buffers[0].data());
        for (size_t i = 0; i < kInputSize; ++i) target[i] = static_cast<_Float16>(input[i]);
        execute(weights, field);
    }

    void runArgb(const uint32_t* input, float* weights, float* field) {
        if (!phonePriorityConfigured) {
            phonePriorityConfigured = true;
            executionOptions.highPriority = true;
            for (auto& model : models) model.reset();
        }
        buffers[0].resize(kInputSize * sizeof(float16_t));
        auto* target = reinterpret_cast<float16_t*>(buffers[0].data());
        constexpr size_t pixels = kInputSize / 3;
        const auto byteMask = vdupq_n_u32(255);
        for (size_t i = 0; i < pixels; i += 4) {
            const auto argb = vld1q_u32(input + i);
            const auto red = vandq_u32(vshrq_n_u32(argb, 16), byteMask);
            const auto green = vandq_u32(vshrq_n_u32(argb, 8), byteMask);
            const auto blue = vandq_u32(argb, byteMask);
            vst1_f16(target + i, vcvt_f16_f32(vcvtq_f32_u32(red)));
            vst1_f16(target + pixels + i, vcvt_f16_f32(vcvtq_f32_u32(green)));
            vst1_f16(target + pixels * 2 + i, vcvt_f16_f32(vcvtq_f32_u32(blue)));
        }
        execute(weights, field);
    }

private:
    void execute(float* weights, float* field) {
        auto start = std::chrono::steady_clock::now();
        for (size_t i = 0; i < subgraphs.size(); ++i) {
            auto result = execute_subgraph(subgraphs[i], device, buffers, i, false, false,
                    cacheDir, false, executionOptions, &models[i]);
            if (!result.ok && (executionOptions.reusableExecution || executionOptions.burst ||
                               executionOptions.highPriority)) {
                executionOptions.reusableExecution = false;
                executionOptions.burst = false;
                executionOptions.highPriority = false;
                for (auto& model : models) model.reset();
                result = execute_subgraph(subgraphs[i], device, buffers, i, false, false,
                        cacheDir, false, executionOptions, &models[i]);
                __android_log_print(ANDROID_LOG_WARN, "Metric3dNpu",
                        "optimized execution disabled after subgraph %zu", i);
            }
            if (!result.ok || result.accepted != subgraphs[i].ops.size()) {
                models[i].reset();
                throw std::runtime_error("subgraph " + std::to_string(i) + ": " + result.error);
            }
        }
        copyOutput(resultBuffers[0], weights, kWeightSize);
        copyOutput(resultBuffers[1], field, kFieldSize);
        const double ms = std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - start).count();
        const auto reusable = std::count_if(models.begin(), models.end(),
                [](const auto& model) { return model && model->executionReusable; });
        __android_log_print(ANDROID_LOG_DEBUG, "Metric3dNpu", "trunk_ms=%.1f reusable=%zu high_priority=%d", ms,
                static_cast<size_t>(reusable), executionOptions.highPriority);
    }

private:
    bool matches(uint32_t id, const std::vector<uint32_t>& shape) const {
        const auto& desc = bufferDescs.at(id);
        return desc.type == ANEURALNETWORKS_TENSOR_FLOAT16 && desc.dims == shape;
    }

    void copyOutput(uint32_t id, float* output, size_t count) const {
        const auto& buffer = buffers.at(id);
        if (buffer.size() != count * sizeof(_Float16)) throw std::runtime_error("Metric3D output size");
        const auto* source = reinterpret_cast<const _Float16*>(buffer.data());
        for (size_t i = 0; i < count; ++i) output[i] = source[i];
    }

    std::vector<BufferDesc> bufferDescs;
    std::vector<SharedBuffer> buffers;
    std::vector<Subgraph> subgraphs;
    std::vector<uint32_t> resultBuffers;
    std::vector<std::unique_ptr<ModelHolder>> models;
    const std::string cacheDir;
    RuntimeOptions executionOptions{ANEURALNETWORKS_PREFER_FAST_SINGLE_ANSWER, true, false, false,
                                    "mtk-neuron_shim", false, false, true};
    const ANeuralNetworksDevice* device = nullptr;
    bool phonePriorityConfigured = false;
};

std::string readString(JNIEnv* env, jstring text) {
    const char* chars = env->GetStringUTFChars(text, nullptr);
    if (!chars) throw std::runtime_error("Metric3D path unavailable");
    std::string result(chars);
    env->ReleaseStringUTFChars(text, chars);
    return result;
}

float* readBuffer(JNIEnv* env, jobject buffer, size_t elements) {
    auto* data = static_cast<float*>(env->GetDirectBufferAddress(buffer));
    if (!data || env->GetDirectBufferCapacity(buffer) != static_cast<jlong>(elements)) {
        throw std::runtime_error("Metric3D requires a matching direct FloatBuffer");
    }
    return data;
}

void reportError(JNIEnv* env, const std::exception& error) {
    if (!env->ExceptionCheck()) env->ThrowNew(env->FindClass("java/lang/IllegalStateException"), error.what());
}
} // namespace

extern "C" JNIEXPORT jlong JNICALL Java_com_elabrador_mobilenavigation_MonocularDepth_createPlan(
        JNIEnv* env, jobject, jstring path, jstring cache) {
    try {
        return reinterpret_cast<jlong>(new Metric3dPlan(readString(env, path), readString(env, cache)));
    } catch (const std::exception& error) {
        reportError(env, error);
        return 0;
    }
}

extern "C" JNIEXPORT void JNICALL Java_com_elabrador_mobilenavigation_MonocularDepth_runPlan(
        JNIEnv* env, jobject, jlong handle, jobject input, jobject weights, jobject field) {
    try {
        if (!handle) throw std::runtime_error("Metric3D plan closed");
        reinterpret_cast<Metric3dPlan*>(handle)->run(readBuffer(env, input, kInputSize),
                readBuffer(env, weights, kWeightSize), readBuffer(env, field, kFieldSize));
    } catch (const std::exception& error) {
        reportError(env, error);
    }
}

extern "C" JNIEXPORT void JNICALL Java_com_elabrador_mobilenavigation_MonocularDepth_runArgbPlan(
        JNIEnv* env, jobject, jlong handle, jintArray argb, jobject weights, jobject field) {
    jint* pixels = nullptr;
    try {
        if (!handle || !argb || env->GetArrayLength(argb) != kInputSize / 3) {
            throw std::runtime_error("Metric3D ARGB input size");
        }
        float* outputWeights = readBuffer(env, weights, kWeightSize);
        float* outputField = readBuffer(env, field, kFieldSize);
        pixels = env->GetIntArrayElements(argb, nullptr);
        if (!pixels) return;
        reinterpret_cast<Metric3dPlan*>(handle)->runArgb(
                reinterpret_cast<const uint32_t*>(pixels), outputWeights, outputField);
        env->ReleaseIntArrayElements(argb, pixels, JNI_ABORT);
    } catch (const std::exception& error) {
        if (pixels) env->ReleaseIntArrayElements(argb, pixels, JNI_ABORT);
        reportError(env, error);
    }
}

extern "C" JNIEXPORT void JNICALL Java_com_elabrador_mobilenavigation_MonocularDepth_upsampleDepth(
        JNIEnv* env, jobject, jobject weights, jobject field, jfloatArray output) {
    try {
        if (!output || env->GetArrayLength(output) != metric3d::kDepthSize) {
            throw std::runtime_error("Metric3D depth output size");
        }
        const float* logits = readBuffer(env, weights, kWeightSize);
        const float* depth = readBuffer(env, field, kFieldSize);
        float* pixels = env->GetFloatArrayElements(output, nullptr);
        if (!pixels) return;
        metric3d::upsampleDepth(logits, depth, pixels);
        env->ReleaseFloatArrayElements(output, pixels, 0);
    } catch (const std::exception& error) {
        reportError(env, error);
    }
}

extern "C" JNIEXPORT void JNICALL Java_com_elabrador_mobilenavigation_MonocularDepth_closePlan(
        JNIEnv*, jobject, jlong handle) {
    delete reinterpret_cast<Metric3dPlan*>(handle);
}
