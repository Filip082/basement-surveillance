#!/bin/sh
# Tries RadioLib's init with the usual clock settings; then listens 60 s with the first one that works.
echo "=== RadioLib control test ==="
for v in 1.6 1.8 1.7 none; do
  ./rl_test $v && { echo; echo ">>> '$v' works. Listening 60 s for frames (start the nRF now) ..."; ./rl_test $v dcdc 60; exit 0; }
  echo
done
echo ">>> No setting got the radio into RX mode with RadioLib either -> hardware / power / module."
exit 1
