#!/usr/bin/env python3
# COPY. The canonical file is tools/pefdisasm.py in the disassembly toolkit of these
# scripts, kept outside this repository; fix it there
# and re-copy. This repository is retired, so this copy exists only so
# port/ can run standalone -- do not edit it to diverge.
# Verify with tools/check_copies.sh ($CYTHERA_TOOLS). Source sha256 79262298a82f4155526f8ab361fa5c8e8f7d0790b0bbd21c749723dbf043f9df.
"""Disassemble a range of the PEF code section.

    python3 tools/pefdisasm.py <Cythera.data> <start> [end|+length]

Addresses are offsets within the code section -- the same ones
cythera_symbols.txt lists and the interpreter's CYT_WATCH_PC accepts. Symbols
are printed as labels where they land, and branch displacements are resolved
to absolute code-section addresses so reading control flow needs no mental
arithmetic.
"""
import os, re, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pefdump import Pef

def _llvm_mc():
    """Find llvm-mc. Homebrew installs it keg-only under llvm@NN/bin, off PATH."""
    import glob
    import shutil
    found = shutil.which('llvm-mc')
    if found:
        return found
    for pat in ('/opt/homebrew/opt/llvm*/bin/llvm-mc',
                '/usr/local/opt/llvm*/bin/llvm-mc'):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return 'llvm-mc'          # let the failure name it


LLVM_MC = _llvm_mc()


def code_section(path):
    p = Pef(open(path, 'rb').read())
    for s in p.sections:
        if s['kindname'] == 'code':
            return p.b[s['coff']:s['coff'] + s['unpacked']]
    raise SystemExit("no code section in " + path)


HERE = os.path.dirname(os.path.abspath(__file__))


def symbols(data=None):
    # reference/ is where this repository has it; the repository root is
    # honoured too, for a copy dropped in beside the port's scripts.
    for cand in (os.path.join(HERE, '..', 'reference', 'cythera_symbols.txt'),
                 os.path.join(HERE, '..', 'cythera_symbols.txt')):
        if os.path.exists(cand):
            path = cand
            break
    else:
        path = os.path.join(HERE, '..', 'cythera_symbols.txt')
    out = {}
    if os.path.exists(path):
        for line in open(path):
            m = re.match(r'\s*0x([0-9A-Fa-f]+)\s+\d+\s+\d+\s+\S+\s+(.*\S)', line)
            if m:
                out[int(m.group(1), 16)] = m.group(2)
    # The path of a call to an imported routine is through cross-TOC glue, so a
    # branch lands on
    # an unnamed stub rather than on "GetNewDialog". port/build/glue.txt pairs
    # every stub with its import; regenerate it with
    #   port/build/cythera <data fork> --dump-glue port/build/glue.txt
    # The dormant port is not built, so the stubs are found the way
    # fnindex.py finds them when glue.txt is absent (23 October 2026).
    glue = os.path.join(HERE, '..', 'port', 'build', 'glue.txt')
    if os.path.exists(glue):
        for line in open(glue):
            addr, _, name = line.strip().partition(' ')
            if name:
                out.setdefault(int(addr, 16), name + ' [import]')
    elif data:
        import fnindex
        for addr, (name, lib) in fnindex.glue_stubs(fnindex.Image(data)).items():
            out.setdefault(addr, name + ' [import]')
        out.setdefault(fnindex.PTR_GLUE, 'pointer glue [r12 is the transition vector]')
        for addr, name in fnindex.RUNTIME.items():
            out.setdefault(addr + 4, name + ' [runtime]')
    return out


# llvm-mc prints branch displacements, not targets, and in two shapes: a bare
# "b .+136" and a conditional "bt 2, .+152".
DISP = re.compile(r'^(.*?)\.([+-]\d+)\s*$')


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    data, start = sys.argv[1], int(sys.argv[2], 0)
    if len(sys.argv) > 3:
        arg = sys.argv[3]
        end = start + int(arg[1:], 0) if arg.startswith('+') else int(arg, 0)
    else:
        end = start + 0x80
    code = code_section(data)
    syms = symbols(data)
    # A bl lands on a routine's first instruction, one word before the
    # address cythera_symbols.txt has (memory note pef-call-scan-technique),
    # so a target is named from either.
    targets = dict(syms)
    for addr, name in syms.items():
        targets.setdefault(addr - 4, name)
    words = code[start:end]
    hexin = ' '.join(f'0x{b:02x}' for b in words)
    got = subprocess.run([LLVM_MC, '--disassemble', '--triple=powerpc'],
                         input=hexin, capture_output=True, text=True)
    lines = [l.strip() for l in got.stdout.splitlines()
             if l.strip() and not l.strip().startswith('.')]
    # llvm-mc prints nothing for a word it cannot decode (a routine's
    # traceback table, its name in ASCII), only a warning naming the column.
    # Pairing its lines with the words by position then put every later
    # instruction beside an earlier address: for a range that began in the
    # data before a routine, that routine was printed up to nine words out
    # of step
    # (found 11 October 2026, reading TActiveMonster::CanMove). The warnings'
    # columns say which words were skipped; each byte is five characters wide.
    bad = {(int(m.group(1)) - 1) // 5 // 4
           for m in re.finditer(r'<stdin>:1:(\d+): warning: invalid instruction',
                                got.stderr)}
    nwords = len(words) // 4
    if len(lines) + len(bad) != nwords:
        raise SystemExit(f"llvm-mc gave {len(lines)} instructions and "
                         f"{len(bad)} undecodable words for {nwords} words")
    it = iter(lines)
    for i in range(nwords):
        insn = '.long' if i in bad else next(it)
        addr = start + i * 4
        if addr in syms:
            print(f"\n{addr:08x} <{syms[addr]}>:")
        m = DISP.match(insn)
        if m:
            target = addr + int(m.group(2))
            label = targets.get(target)
            insn = (m.group(1) + f"0x{target:x}" +
                    (f" <{label}>" if label else ""))
        word = int.from_bytes(words[i * 4:i * 4 + 4], 'big')
        print(f"{addr:08x}  {word:08x}  {insn}")
    rest = [l for l in got.stderr.splitlines()
            if l.strip() and 'invalid instruction' not in l]
    if got.returncode or (rest and not bad):
        sys.stderr.write(got.stderr)


if __name__ == '__main__':
    main()
