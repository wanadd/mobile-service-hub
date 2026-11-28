# Source this file from the Mobile Service Hub project root on this Mac.
if [ ! -f msh/__init__.py ] || [ ! -f .venv/bin/activate ]; then
    printf '%s\n' 'Run from the project root with .venv installed.' >&2
    return 1
fi
. .venv/bin/activate
export JAVA_HOME=/opt/homebrew/opt/openjdk/libexec/openjdk.jdk/Contents/Home
export ANDROID_HOME=/opt/homebrew/share/android-commandlinetools
export PATH="$ANDROID_HOME/build-tools/37.0.0:$JAVA_HOME/bin:/opt/homebrew/bin:$PATH"
