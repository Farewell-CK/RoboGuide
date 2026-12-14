cmake_minimum_required(VERSION 3.22)
project(vins_phone_estimator LANGUAGES CXX)

set(vins_sources "${CMAKE_CURRENT_SOURCE_DIR}/estimator")
add_library(vins_phone_estimator SHARED
    estimator_bridge.cpp
    estimator/estimator.cpp
    estimator/feature_manager.cpp
    estimator/factor/marginalization_factor.cpp
    estimator/factor/pose_local_parameterization.cpp
    estimator/factor/projection_factor.cpp
    estimator/factor/projection_td_factor.cpp
    estimator/initial/initial_aligment.cpp
    estimator/initial/initial_ex_rotation.cpp
    estimator/initial/initial_sfm.cpp
    estimator/initial/solve_5pts.cpp
    estimator/utility/utility.cpp)

set_target_properties(vins_phone_estimator PROPERTIES
    CXX_STANDARD 14 CXX_STANDARD_REQUIRED YES
    CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN YES)
target_compile_definitions(vins_phone_estimator PRIVATE EIGEN_DONT_PARALLELIZE)
target_compile_options(vins_phone_estimator PRIVATE -include "${CMAKE_CURRENT_SOURCE_DIR}/ndk_compat.h")
target_include_directories(vins_phone_estimator PRIVATE "${vins_sources}" ros_compat)
target_include_directories(vins_phone_estimator SYSTEM PRIVATE
    "${VINS_DEPS}" "${VINS_DEPS}/eigen3" "${VINS_OPENCV}/include"
    "${VINS_DEPS}/ceres-android/include"
    "${VINS_DEPS}/ceres-solver-1.14.0/internal/ceres/miniglog")

add_library(opencv_java4 SHARED IMPORTED)
set_target_properties(opencv_java4 PROPERTIES
    IMPORTED_LOCATION "${VINS_OPENCV}/libs/android.arm64-v8a/libopencv_java4.so")
execute_process(COMMAND "${CMAKE_CXX_COMPILER}" --print-resource-dir
    OUTPUT_VARIABLE clang_resources OUTPUT_STRIP_TRAILING_WHITESPACE
    COMMAND_ERROR_IS_FATAL ANY)
target_link_options(vins_phone_estimator PRIVATE "LINKER:--exclude-libs,ALL")
target_link_libraries(vins_phone_estimator PRIVATE
    "${VINS_DEPS}/ceres-android/lib/libceres.a" opencv_java4 log
    "${clang_resources}/lib/linux/aarch64/libomp.a")
