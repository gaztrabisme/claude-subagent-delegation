#!/bin/sh
# M-02 / M-03 live probes for Apple container 1.7.1. No root. Run: sh probe.sh > results.txt 2>&1
IMG=node:22-slim
D=sha256:b382a823eb111a88d93674b98be1ac9aaaf89bb21d43dacb4f1a9881298962e6
echo "== version"; container --version
echo "== M-02a cpus and memory (--cpus 1 -m 512M)"
container run --rm --cpus 1 -m 512M $IMG sh -c 'nproc; grep MemTotal /proc/meminfo'
echo "== M-02b memory cap enforced: allocate 900 MB in a 512M VM"
container run --rm -m 512M $IMG node -e 'const a=[];try{for(let i=0;i<90;i++)a.push(Buffer.alloc(10*1024*1024,1));console.log("allocated",a.length*10,"MB")}catch(e){console.log("alloc error",e.message)}'; echo "exit=$?"
echo "== M-02c PID limit: --ulimit nproc=64 as uid 1000, try 200 background sleeps"
container run --rm --ulimit nproc=64:64 -u 1000 $IMG sh -c 'n=0; i=0; while [ $i -lt 200 ]; do sleep 30 & [ $? -eq 0 ] && n=$((n+1)); i=$((i+1)); done 2>/dev/null; echo started=$n; ps -e | wc -l; ulimit -u'
echo "== M-02d root disk: default size of / and a 3 GiB write"
container run --rm $IMG sh -c 'df -h / | tail -1; dd if=/dev/zero of=/big bs=1M count=3072 2>&1 | tail -1; df -h / | tail -1'
echo "== M-02e tmpfs with size cap 2g, write 3 GiB"
container run --rm -m 4G --tmpfs /work $IMG sh -c 'df -h /work | tail -1; dd if=/dev/zero of=/work/big bs=1M count=3072 2>&1 | tail -1'
echo "== M-03a --network none accepted, no route out"
container run --rm --network none $IMG sh -c 'cat /proc/net/route | wc -l; ls /sys/class/net; node -e "require(\"https\").get(\"https://example.com\",r=>console.log(\"REACHED\",r.statusCode)).on(\"error\",e=>console.log(\"blocked\",e.code))"'
echo "== M-03b run by digest of a local-only image (no registry has it)"
container run --rm --network none "docker.io/library/p0-claude@$D" sh -c 'echo ran-by-digest' ; echo "exit=$?"
echo "== M-03c wrong digest is refused"
container run --rm --network none "docker.io/library/p0-claude@sha256:0000000000000000000000000000000000000000000000000000000000000000" true; echo "exit=$?"
