set -x
export CSC_FOR_PULL_REQUEST=true
mkdir -p out; cd probe; sw_vers
build() { # name, more arguments
  n=$1; shift; npx electron-builder --mac dir -c.directories.output=dist-$n "$@" > ../out/build-$n.log 2>&1 || tail -30 ../out/build-$n.log
  grep -i "sign" ../out/build-$n.log
  A=$(ls -d $PWD/dist-$n/mac*/Probe.app)
  { codesign -dvv -r- "$A"; codesign --verify --deep --strict "$A" && echo "WHOLE"; codesign --verify "$A"; echo "plain verify $?"; } > ../out/signature-$n.txt 2>&1; cat ../out/signature-$n.txt
}
try() { # name
  A=$(ls -d $PWD/dist-$1/mac*/Probe.app); L=$PWD/../out/log-$1.txt
  rm -rf /Applications/Probe.app; cp -R "$A" /Applications/Probe.app
  open -n --env PROBE_OUT="$L" --env ELECTRON_DEBUG_NOTIFICATIONS=1 --stderr $PWD/../out/stderr-$1.txt /Applications/Probe.app
  sleep 6; screencapture -x ../out/screen-$1-a.png
  osascript -e 'tell application "System Events" to tell process "NotificationCenter" to get entire contents of window 1' > ../out/ui-$1.txt 2>&1
  osascript ../probe/allow.applescript >> ../out/ui-$1.txt 2>&1
  sleep 18; screencapture -x ../out/screen-$1-b.png
  sleep 30; screencapture -x ../out/screen-$1-c.png; cat "$L"; cat ../out/stderr-$1.txt | grep -i notif; cat ../out/ui-$1.txt | cut -c1-1500
  pkill -x Probe; sleep 2
}
build adhoc -c.mac.identity=-
cp -R dist-adhoc dist-fixedname
A=$(ls -d $PWD/dist-fixedname/mac*/Probe.app)
codesign --force --sign - --identifier com.example.signature-probe -r='designated => identifier "com.example.signature-probe"' "$A"
{ codesign -dvv -r- "$A"; codesign --verify --deep --strict "$A" && echo "WHOLE"; } > ../out/signature-fixedname.txt 2>&1; cat ../out/signature-fixedname.txt
try fixedname
