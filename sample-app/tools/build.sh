#!/usr/bin/env bash
# Build the debug APK. Copied from crosspass-android/tools/build.sh, with two additions:
# it runs from any directory, and it finds Java and the Android SDK when they are not set.
set -e
cd "$(dirname "$0")/.."

# Use the Java runtime bundled with Android Studio unless JAVA_HOME is already set
export JAVA_HOME="${JAVA_HOME:-/Applications/Android Studio.app/Contents/jbr/Contents/Home}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"

rm -f app/build/outputs/apk/debug/app-debug.apk

./gradlew clean :app:assembleDebug --no-daemon

if [ -f "app/build/outputs/apk/debug/app-debug.apk" ]; then
    echo ""
    echo "✓ APK built successfully:"
    echo "  $(pwd)/app/build/outputs/apk/debug/app-debug.apk"
else
    echo ""
    echo "✗ APK not found at expected location"
    exit 1
fi
