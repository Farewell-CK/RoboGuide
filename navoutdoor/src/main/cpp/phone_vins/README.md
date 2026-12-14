# Phone VINS-Mono estimator

This Android port retains the GPL-3.0 license from eLabrador VINS-Mono. The estimator and JNI bridge come from RoboGuide commit `6432b7c3144254393fe2ca42ed79680094baaab3`. The phone uses the recovered estimator sources through `PhoneVinsEstimator`. D455f uses the existing JNI estimator and feature tracker libraries, and the phone also uses that feature tracker. [RoboGuide source](https://github.com/Farewell-CK/RoboGuide/tree/6432b7c3144254393fe2ca42ed79680094baaab3/apps/mobile-navigation)

The phone uses its effective focal length to convert the two-view RANSAC tolerance from pixels to normalized coordinates. For the phone, the initial two-view pair must span at least one intermediate frame so forward triangulation has another view. It commits visual–inertial initialization state after validating the scale, gravity and motion. A discontinuous tracking output restarts VINS and therefore starts a new pose generation.

Run `bash tools/build_phone_vins.sh /path/to/opencv-4.11.0.aar` with the Android SDK available. The script builds the standalone ARM64 library and puts it in `navoutdoor/src/main/jniLibs/arm64-v8a` for Gradle to package.
