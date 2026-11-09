import re, sys, pathlib
root = pathlib.Path(sys.argv[1])
for kind in ("sources", "embeds"):
    on, off = [], []
    for f in sorted((root / kind).rglob("*.ts")):
        t = f.read_text(encoding="utf-8")
        for m in re.finditer(r"make(?:Sourcerer|Embed)\(\{(.*?)\n\}\)", t, re.S):
            b = m.group(1)
            i = re.search(r"\bid:\s*'([^']+)'", b); r = re.search(r"\brank:\s*(\d+)", b)
            d = re.search(r"\bdisabled:\s*(true|false)", b); fl = re.search(r"flags:\s*\[([^\]]*)\]", b)
            row = f"{i.group(1) if i else '?'}(r{r.group(1) if r else '?'}{',' + fl.group(1).replace('flags.', '') if fl and fl.group(1) else ''})"
            (off if d and d.group(1) == "true" else on).append(row)
    print(f"{kind}: enabled {len(on)}: {', '.join(on)}\n  disabled {len(off)}: {', '.join(off)}\n")
