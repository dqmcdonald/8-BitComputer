#!/usr/bin/env python3
"""Put the data, LA and LB buses on the 8-bit computer connectors in MSB-first order.

Convention (same as Registers): DataBus / SideRailLeft pins 3-10 = D7..D0,
11-18 = LA7..LA0, 19-26 = LB7..LB0.

For each schematic given, this:
  1. renames those pins in the embedded DQM:DataBus and DQM:SideRailLeft symbols;
  2. renames the global label wired to each of those connector pins to match.
All other pin names (ZFlag2, COUO, ...) and all other labels are left alone, so
the rest of the circuit keeps its nets and only the connector pins move.
It is idempotent. The PCB is NOT changed: run "Update PCB from Schematic" after.

Usage: fix_bus_order.py [--write] file.kicad_sch ...      (default is a dry run)
Close the schematic in KiCad before using --write.
"""
import argparse
import re
import sys

PIN_NAME, NET_NAME = {}, {}
for first, pin_prefix, net_prefix in ((3, "DBus", "BUS"), (11, "LABus", "LBA"), (19, "LBBus", "LBB")):
    for i in range(8):
        PIN_NAME[str(first + i)] = f"{pin_prefix}{7 - i}"
        NET_NAME[str(first + i)] = f"{net_prefix}{7 - i}"
SYMBOLS = ("DQM:DataBus", "DQM:SideRailLeft")
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+')


class Node(list):
    """An s-expression list; atoms are (text, start, end) tuples."""

    def kids(self, key):
        return [c for c in self if isinstance(c, Node) and c and c[0][0] == key]

    def val(self, i=1):
        return self[i][0].strip('"')


def parse(text):
    stack = [Node()]
    for m in TOKEN.finditer(text):
        if m[0] == "(":
            stack.append(Node())
        elif m[0] == ")":
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append((m[0], m.start(), m.end()))
    return stack[0][0]


def xy(node):
    # Work in integer nanometre-ish units so that comparisons are exact.
    return round(float(node.val(1)) * 10000), round(float(node.val(2)) * 10000)


def on_segment(p, a, b):
    cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    return (cross == 0 and min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def reachable(start, wires):
    """Points and wires joined to `start` through wire ends (including T joints)."""
    points, used, grew = {start}, [], True
    while grew:
        grew = False
        for w in wires:
            if w not in used and (any(on_segment(p, *w) for p in points)
                                  or any(on_segment(e, *u) for e in w for u in used)):
                used.append(w)
                points.update(w)
                grew = True
    return points, used


def plan(path, text):
    root = parse(text)
    edits, notes = {}, []

    def replace(atom, new, what):
        old, start, end = atom
        if old != f'"{new}"':
            edits[(start, end)] = f'"{new}"'
            notes.append(f"{what}: {old.strip(chr(34))} -> {new}")

    pin_at = {}
    for sym in root.kids("lib_symbols")[0].kids("symbol"):
        if sym.val() not in SYMBOLS:
            continue
        pins = {p.kids("number")[0].val(): p for u in sym.kids("symbol") for p in u.kids("pin")}
        if len(pins) != (76 if sym.val() == SYMBOLS[0] else 38):
            raise ValueError(f"{sym.val()} has {len(pins)} pins: not the current connector")
        for number, name in PIN_NAME.items():
            atom = pins[number].kids("name")[0][1]
            if atom[0].strip('"')[:-1] != name[:-1]:
                raise ValueError(f"{sym.val()} pin {number} is {atom[0]}, expected {name[:-1]}n")
            replace(atom, name, f"symbol {sym.val()} pin {number}")
        pin_at[sym.val()] = {n: xy(p.kids("at")[0]) for n, p in pins.items()}

    wires = [tuple(xy(p) for p in w.kids("pts")[0].kids("xy")) for w in root.kids("wire")]
    labels = [(xy(l.kids("at")[0]), l) for l in root.kids("global_label")]
    for inst in root.kids("symbol"):
        lib_id = inst.kids("lib_id")[0].val()
        if lib_id not in SYMBOLS:
            continue
        ref = next(p.val(2) for p in inst.kids("property") if p.val() == "Reference")
        at = inst.kids("at")[0]
        if float(at.val(3)) or inst.kids("mirror") or inst.kids("lib_name"):
            raise ValueError(f"{ref} is rotated, mirrored or has a local symbol: not supported")
        x, y = xy(at)
        for number, net in NET_NAME.items():
            px, py = pin_at[lib_id][number]
            points, used = reachable((x + px, y - py), wires)
            found = [l for p, l in labels if p in points or any(on_segment(p, *w) for w in used)]
            if len(found) != 1 or found[0].val()[:-1] != net[:-1]:
                raise ValueError(f"{ref} pin {number}: expected one {net[:-1]}n label, "
                                 f"found {[l.val() for l in found]}")
            replace(found[0][1], net, f"{ref} pin {number} label")
    if not pin_at:
        notes.append("no DataBus/SideRailLeft symbols here")
    for (start, end), new in sorted(edits.items(), reverse=True):
        text = text[:start] + new + text[end:]
    return text, len(edits), notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--write", action="store_true", help="save the changes")
    ap.add_argument("-v", "--verbose", action="store_true", help="list every change")
    args = ap.parse_args()
    failed = False
    for path in args.files:
        with open(path, encoding="utf-8", newline="") as f:
            old = f.read()
        try:
            new, count, notes = plan(path, old)
        except ValueError as e:
            print(f"{path}: SKIPPED, {e}")
            failed = True
            continue
        print(f"{path}: {count} changes{' written' if args.write and count else ''}")
        if args.verbose:
            print("".join(f"    {n}\n" for n in notes), end="")
        if args.write and count:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
