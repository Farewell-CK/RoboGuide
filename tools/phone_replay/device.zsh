#!/bin/zsh
# Run from the project's Android SDK/JDK environment. App must be debuggable.
set -euo pipefail
if (( $# < 4 )); then
  echo 'device.zsh SERIAL APK INPUT_DIR OUTPUT [rounds] [ab|overlap|depth|temporal]' >&2
  exit 2
fi
here=${0:A:h}
root=${here:h:h}
serial=$1
pkg=com.seaway.guideassistant.swinl.archive
input=${3:A}
out=${4:A}
rounds=${5:-1}
mode=${6:-ab}
[[ $rounds == <-> && $rounds -gt 0 && ($mode == ab || $mode == overlap || $mode == depth || $mode == temporal) ]] || exit 2
work=$(mktemp -d)
dir=code_cache/rg-replay-${work:t}
base=/data/user/0/$pkg
device=$base/$dir
adb_cmd=(adb -s "$serial")
cleanup_replay() {
  "${adb_cmd[@]}" shell "run-as $pkg rm -rf $dir" >/dev/null || true
  rm -rf -- "$work"
}
trap cleanup_replay EXIT
apk=$("${adb_cmd[@]}" shell pm path "$pkg"|sed -n 's/^package://p'|tr -d '\r')
[[ $apk == /*/base.apk ]] || exit 3
# Avoid loading a second full model if the navigation process is active.
if "${adb_cmd[@]}" shell "pidof $pkg" >/dev/null; then echo 'Navigation process is still running' >&2; exit 3; fi
sdk=$ANDROID_HOME/platforms/android-36/android.jar
jarpath=$(find "$root/navoutdoor/build/intermediates/runtime_library_classes_jar/swinlDebug" -name classes.jar |head -1)
mkdir -p "$work"/{classes,dex,lib,frames}
javac -source 11 -target 11 -cp "$sdk:$jarpath" -d "$work/classes" "$here/NavigationReplay.java" "$here/DepthCheck.java"
"$ANDROID_HOME"/build-tools/35.0.0/d8 --lib "$sdk" --min-api 29 --output "$work/dex" "$work"/classes/com/elabrador/mobilenavigation/*.class
(cd "$work/dex"; jar cf ../replay.jar classes.dex)
unzip -jq "$2" 'lib/arm64-v8a/libonnxruntime*.so' 'lib/arm64-v8a/libelabrador_native.so' 'lib/arm64-v8a/librealsense2.so' 'lib/arm64-v8a/libswinl_plan.so' 'lib/arm64-v8a/libc++_shared.so' 'lib/arm64-v8a/libopencv_java4.so' -d "$work/lib"
unzip -jq "$2" 'assets/glasses-depth/trunk.plan' 'assets/glasses-depth/tail.onnx' -d "$work"
if [[ $mode == depth ]];then
  cp "$input"/{*.png,index.json} "$work/frames/"
elif [[ $mode == temporal ]];then
  cp "$input"/{*.png,*.depth,*.json} "$work/frames/"
else
  cp "$input"/{*.png,*.labels,*.depth,*.confidence,*.json} "$work/frames/"
fi
"${adb_cmd[@]}" shell "run-as $pkg mkdir -p $dir/cache"
COPYFILE_DISABLE=1 tar -C "$work" -cf - frames lib replay.jar trunk.plan tail.onnx | "${adb_cmd[@]}" shell -T "run-as $pkg tar -C $dir -xf -"
"${adb_cmd[@]}" shell "run-as $pkg chmod 400 $dir/replay.jar"
runner="run-as $pkg env CLASSPATH=$device/replay.jar:$apk LD_LIBRARY_PATH=$device/lib app_process -Djava.library.path=$device/lib /system/bin com.elabrador.mobilenavigation"
if [[ $mode == depth ]];then
  "${adb_cmd[@]}" shell "$runner.DepthCheck $device/frames $device/trunk.plan $device/tail.onnx $device/cache" > "$out"
  "${adb_cmd[@]}" exec-out "run-as $pkg sh -c 'cd $dir/frames && tar -cf - *.pred'" |tar -C "$input" -xf -
else
  model=$base/files/models/swin-s-navigation-384.plan
  expected=$(unzip -p "$2" assets/models/swin-s-navigation-384.plan | shasum -a 256 | cut -d' ' -f1)
  actual=$("${adb_cmd[@]}" shell "run-as $pkg sha256sum $model" | cut -d' ' -f1)
  [[ $actual == $expected ]] || { echo 'Installed Swin-S plan differs from APK' >&2; exit 4; }
  cache=$base/no_backup/swin-s-navigation-384.plan-nnapi
  "${adb_cmd[@]}" shell "run-as $pkg test -d $cache" || cache=$base/cache/swin-s-navigation-384.plan-nnapi
  "${adb_cmd[@]}" shell "$runner.NavigationReplay $device/frames $model $cache $device/trunk.plan $device/tail.onnx $device/cache $rounds $mode" > "$out"
  if [[ $mode == temporal ]]; then
    "${adb_cmd[@]}" exec-out "run-as $pkg sh -c 'cd $dir/frames && tar -cf - *.leaves'" |tar -C "$input" -xf -
  else
    python3 "$here/check_device.py" "$input/frames.json" "$out" "$rounds"
  fi
fi
