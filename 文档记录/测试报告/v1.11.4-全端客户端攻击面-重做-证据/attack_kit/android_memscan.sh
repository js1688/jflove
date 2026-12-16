PID=$(pidof com.jflove.jflove_app)
: > /data/local/tmp/mem_hits.txt
FOUND=0
while read -r range perms rest; do
  case "$perms" in rw-p) ;; *) continue ;; esac
  start=${range%-*}; end=${range#*-}
  s=$((16#$start)); e=$((16#$end)); len=$((e-s))
  if [ "$len" -le 0 ] || [ "$len" -gt 268435456 ]; then continue; fi
  if dd if=/proc/$PID/mem bs=65536 skip=$((s/65536)) count=$(((len+65535)/65536)) 2>/dev/null | grep -a -q 'eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9'; then
    hits=$(dd if=/proc/$PID/mem bs=65536 skip=$((s/65536)) count=$(((len+65535)/65536)) 2>/dev/null | grep -a -o 'eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9' | wc -l)
    echo "JWT hits=$hits region=$range len=$len" >> /data/local/tmp/mem_hits.txt
    if [ "$FOUND" = "0" ]; then
      dd if=/proc/$PID/mem bs=65536 skip=$((s/65536)) count=$(((len+65535)/65536)) of=/data/local/tmp/region.bin 2>/dev/null
      echo "$s" >> /data/local/tmp/mem_hits.txt
      FOUND=1
    fi
  fi
done < /proc/$PID/maps
echo "done pid=$PID found=$FOUND" >> /data/local/tmp/mem_hits.txt
