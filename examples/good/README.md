# fruit-report (example project whose README is correct)

Totals per fruit from `sales.txt`, using nothing but coreutils and awk.

```console
$ awk '{t[$1] += $2} END {for (f in t) print f, t[f]}' sales.txt | sort
apple 9
banana 3
cherry 12
```

Save the report and check it:

```sh
mkdir -p out
awk '{t[$1] += $2} END {for (f in t) print f, t[f]}' sales.txt | sort > out/report.txt
cd out
```

```console
$ wc -l < report.txt
3
$ cat report.txt
apple 9
...
```
