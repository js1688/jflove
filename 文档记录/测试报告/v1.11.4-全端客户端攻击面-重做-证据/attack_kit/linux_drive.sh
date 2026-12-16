#!/bin/bash
cd /home/tanjun/文档/code/jflove
CP=$1; PP=$2
UI="node scripts/verify/windows_vm_ui.mjs --host 127.0.0.1 --port $CP --timeout 12000"
$UI --fill-sel 'input[type=text]' --fill-val "http://127.0.0.1:$PP" >/dev/null 2>&1
$UI --eval "(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.innerText.includes('连接服务端')); if(b){b.click(); return 'connect-clicked'} return 'no-button'})()" >/dev/null 2>&1
sleep 4
$UI --fill-sel 'input[type=text]' --fill-val 'vmtest' >/dev/null 2>&1
$UI --fill-sel 'input[type=password]' --fill-val 'Vm@Test1234' >/dev/null 2>&1
$UI --eval "(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.innerText.includes('登录')); if(b){b.click(); return 'login-clicked'} return 'no-button'})()" >/dev/null 2>&1
sleep 8
$UI --eval "document.body.innerText.slice(0,60)"
