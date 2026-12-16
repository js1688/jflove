#!/bin/bash
export PATH="$HOME/sdk/android-sdk/platform-tools:$PATH"
PORT=$1; OUTP=${2:-/tmp/jfattack2/android}
adb shell pm clear com.jflove.jflove_app >/dev/null
adb shell am start -n com.jflove.jflove_app/.MainActivity >/dev/null
sleep 8
tap_edit() {
  local idx=$1 text=$2
  adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1
  adb exec-out cat /sdcard/ui.xml > /tmp/jfattack2/_ui_tmp.xml
  local xy
  xy=$(python3 - /tmp/jfattack2/_ui_tmp.xml "$idx" <<'PY'
import sys,xml.etree.ElementTree as ET,re
t=ET.parse(sys.argv[1]); idx=int(sys.argv[2]); eds=[]
for n in t.iter('node'):
    if 'EditText' in n.get('class',''):
        m=re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]',n.get('bounds',''))
        if m: eds.append(((int(m.group(1))+int(m.group(3)))//2,(int(m.group(2))+int(m.group(4)))//2))
eds.sort(key=lambda p:p[1])
print(*eds[idx]) if len(eds)>idx else print('none')
PY
)
  if [ "$xy" = "none" ]; then echo "no edit $idx"; return; fi
  adb shell input tap $xy
  sleep 1
  adb shell input text "$text"
  sleep 1
  adb shell input keyevent 4
  sleep 1
}
tap_edit 0 "http://10.0.2.2:${PORT}"
tap_edit 1 "vmtest"
tap_edit 2 "Vm@Test1234"
adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1
adb exec-out cat /sdcard/ui.xml > ${OUTP}_ui1.xml
BTN=$(python3 - ${OUTP}_ui1.xml <<'PY'
import sys,xml.etree.ElementTree as ET,re
t=ET.parse(sys.argv[1])
for n in t.iter('node'):
    if (n.get('content-desc') or '').strip()=='登录':
        m=re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]',n.get('bounds',''))
        if m: print((int(m.group(1))+int(m.group(3)))//2,(int(m.group(2))+int(m.group(4)))//2); break
PY
)
adb shell input tap $BTN
sleep 10
adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1
adb exec-out cat /sdcard/ui.xml > ${OUTP}_ui2.xml
python3 - ${OUTP}_ui2.xml <<'PY'
import sys
x=open(sys.argv[1],encoding='utf-8').read()
for t in ['文件管理','REDO-FORGED-DISK','登录']:
    print(t, t in x)
PY
