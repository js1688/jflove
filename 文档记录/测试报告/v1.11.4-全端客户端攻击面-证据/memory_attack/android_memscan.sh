PID=$1
JWT=0
found=""
while read -r range perms rest; do
  case "$perms" in
    rw-p) ;;
    *) continue ;;
  esac
  start=${range%-*}; end=${range#*-}
  s=$((16#$start)); e=$((16#$end))
  len=$((e-s))
  if [ "$len" -le 0 ] || [ "$len" -gt 268435456 ]; then continue; fi
  out=$(dd if=/proc/$PID/mem bs=65536 skip=$((s/65536)) count=$(((len+65535)/65536)) 2>/dev/null | grep -a -c 'eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9')
  if [ -n "$out" ] && [ "$out" -gt 0 ]; then
    echo "JWT hits=$out region=$range"
    found=1
  fi
done < /proc/$PID/maps
echo "exit found=$found"
