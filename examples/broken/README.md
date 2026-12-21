# fruit-report (example project whose README has rotted)

The data file was renamed to `sales.txt` but the docs were never updated:

```sh
sort data.txt
```

Someone changed the output format and forgot the README:

```console
$ awk '{t[$1] += $2} END {for (f in t) print f ": " t[f]}' sales.txt | sort
apple 9
banana 3
cherry 12
```

And this step needs a tool nobody wrote down:

```sh
fruitctl publish out/
```
