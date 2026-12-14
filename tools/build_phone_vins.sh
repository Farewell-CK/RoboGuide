#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:?Set ANDROID_SDK_ROOT or ANDROID_HOME}}
ndk=${ANDROID_NDK_HOME:-"$sdk/ndk/27.2.12479018"}
cmake_tools=${ANDROID_CMAKE_BIN:-"$sdk/cmake/3.22.1/bin"}
deps=${VINS_DEPS_DIR:-"$repo/navoutdoor/build/phone-vins-deps"}
parallel=${VINS_BUILD_JOBS:-6}
opencv_aar=${1:?Pass the org.opencv:opencv:4.11.0 AAR used by Gradle}
mkdir -p "$deps"
deps=$(cd "$deps" && pwd)

download() {
    local url=$1 file=$2 sha=$3
    if [[ ! -f "$deps/$file" ]]; then
        curl --fail --silent --show-error --location --retry 2 "$url" -o "$deps/$file.tmp"
        mv "$deps/$file.tmp" "$deps/$file"
    fi
    printf '%s  %s\n' "$sha" "$deps/$file" | shasum -a 256 -c -
}

download https://codeload.github.com/eigenteam/eigen-git-mirror/tar.gz/refs/tags/3.3.7 \
    eigen-3.3.7.tar.gz a8d87c8df67b0404e97bcef37faf3b140ba467bc060e2b883192165b319cea8d
download https://codeload.github.com/ceres-solver/ceres-solver/tar.gz/refs/tags/1.14.0 \
    ceres-1.14.0.tar.gz 1296330fcf1e09e6c2f926301916f64d4a4c5c0ff12d460a9bc5d4c48411518f
[[ -f "$deps/eigen3/Eigen/Core" ]] || {
    tar -xzf "$deps/eigen-3.3.7.tar.gz" -C "$deps"
    ln -sfn eigen-git-mirror-3.3.7 "$deps/eigen3"
}
[[ -f "$deps/ceres-solver-1.14.0/CMakeLists.txt" ]] ||
    tar -xzf "$deps/ceres-1.14.0.tar.gz" -C "$deps"
unzip -qo "$opencv_aar" 'prefab/modules/opencv_java4/include/*' \
    'prefab/modules/opencv_java4/libs/android.arm64-v8a/*' -d "$deps/opencv-4.11"

android_args=(
    -G Ninja "-DCMAKE_MAKE_PROGRAM=$cmake_tools/ninja"
    "-DCMAKE_TOOLCHAIN_FILE=$ndk/build/cmake/android.toolchain.cmake"
    -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-24 -DCMAKE_BUILD_TYPE=Release
)
"$cmake_tools/cmake" -S "$deps/ceres-solver-1.14.0" -B "$deps/ceres-build" \
    "${android_args[@]}" -DANDROID_STL=c++_static \
    -DCMAKE_CXX_FLAGS=-D_LIBCPP_ENABLE_CXX17_REMOVED_RANDOM_SHUFFLE -DCMAKE_POLICY_DEFAULT_CMP0057=NEW \
    "-DCMAKE_INSTALL_PREFIX=$deps/ceres-android" "-DEIGEN_INCLUDE_DIR=$deps/eigen3" \
    -DMINIGLOG=ON -DBUILD_TESTING=OFF -DBUILD_EXAMPLES=OFF -DBUILD_BENCHMARKS=OFF \
    -DSUITESPARSE=OFF -DCXSPARSE=OFF -DLAPACK=OFF
"$cmake_tools/cmake" --build "$deps/ceres-build" --target install --parallel "$parallel"

"$cmake_tools/cmake" -S "$repo/navoutdoor/src/main/cpp/phone_vins" -B "$deps/phone-estimator" \
    "${android_args[@]}" -DANDROID_STL=c++_shared "-DVINS_DEPS=$deps" \
    "-DVINS_OPENCV=$deps/opencv-4.11/prefab/modules/opencv_java4"
"$cmake_tools/cmake" --build "$deps/phone-estimator" --parallel "$parallel"
llvm_bin=$(find "$ndk/toolchains/llvm/prebuilt" -mindepth 2 -maxdepth 2 -type d -name bin -print -quit)
"$llvm_bin/llvm-strip" --strip-unneeded -o "$deps/libvins_phone_estimator.so" \
    "$deps/phone-estimator/libvins_phone_estimator.so"
cp "$deps/libvins_phone_estimator.so" "$repo/navoutdoor/src/main/jniLibs/arm64-v8a/"
