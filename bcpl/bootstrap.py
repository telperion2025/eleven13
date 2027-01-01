# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Runs a BCPL program on this computer, without a PDP-11.

    python3 bcpl/bootstrap.py [-l LINE]... DIRECTORY PROGRAM.BCP ...

It exists for one purpose: the BCPL compiler is written in BCPL, so something
else has to run it the first time. build.py uses it for that, and the tests use
it as a second opinion on what a program should print. It translates BCPL to
Python. Files are looked for and made in DIRECTORY; each LINE answers one
request for an RT-11 command line, and terminal input comes from stdin.

Not supported, because the compiler does without them: GOTO and labels, LEVEL,
LONGJUMP, APTOVEC and CASE labels inside a nested command.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rt11disk import from_rad50, to_rad50

KEYWORDS = set("""AND ABS BE BREAK BY CASE DO DEFAULT EQ EQV ELSE ENDCASE FALSE FOR FINISH
GOTO GE GR GLOBAL GET IF INTO LET LV LE LS LOGOR LOGAND LOOP LSHIFT MANIFEST NE NOT NEQV
NEEDS OR RESULTIS RETURN REM RSHIFT RV REPEAT REPEATWHILE REPEATUNTIL SWITCHON STATIC
SECTION TO TEST TRUE THEN TABLE UNTIL UNLESS VEC VALOF WHILE""".split())
SAME = {"EQ": "=", "NE": "~=", "GE": ">=", "LE": "<=", "GR": ">", "LS": "<", "NOT": "~",
        "LOGAND": "&", "LOGOR": "|", "LSHIFT": "<<", "RSHIFT": ">>", "RV": "!", "LV": "@",
        "THEN": "DO", "ELSE": "OR", "{": "$(", "}": "$)", "\\/": "|", "/\\": "&", "\\=": "~=",
        "\\": "~", "^=": "~=", "^": "~"}
TOKEN = re.compile(r"""(?P<space>[ \t\r\f\0]+|//[^\n]*|/\*.*?\*/)|(?P<nl>\n)
|(?P<tag>\$[()][A-Za-z0-9.]*)
|(?P<num>\#[Xx][0-9A-Fa-f]+|\#[Bb][01]+|\#[0-7]+|[0-9]+)|(?P<name>[A-Za-z][A-Za-z0-9._]*)
|(?P<str>"(?:\*\n\s*\*|\*.|[^"*])*")|(?P<chr>'(?:\*.|[^'*])')
|(?P<op>:=|~=|\\=|\^=|<=|>=|<<|>>|->|/\\|\\/|<>|.)""", re.X | re.S)
ESCAPES = {"N": 10, "T": 9, "S": 32, "B": 8, "P": 12, "C": 13, "E": 27}
BINARY = {"*": 35, "/": 35, "REM": 35, "+": 34, "-": 34, "=": 30, "~=": 30, "<": 30, ">": 30,
          "<=": 30, ">=": 30, "<<": 25, ">>": 25, "&": 23, "|": 22, "EQV": 21, "NEQV": 21,
          "->": 13}

Tree = Any                              # nested tuples, or a list for a sequence


class BcplError(Exception):
    """The program is wrong, or uses something that is not supported."""


def s16(value: int) -> int:
    return ((value + 32768) & 65535) - 32768


def unescape(text: str) -> bytes:
    out, i = bytearray(), 0
    text = re.sub(r"\*\n\s*\*", "", text)
    while i < len(text):
        if text[i] == "*":
            i += 1
            out.append(ESCAPES.get(text[i].upper(), ord(text[i])))
        else:
            out.append(ord(text[i]))
        i += 1
    return bytes(out)


class Parser:
    """Recursive descent, with the same rules as BCPL.BCP."""

    def __init__(self, directory: Path, name: str) -> None:
        self.directory = directory
        self.tokens: list[tuple[str, Any, bool, str]] = []
        self.scan(name)
        self.tokens.append(("eof", None, True, name))
        self.i = 0

    def scan(self, name: str) -> None:
        text = (self.directory / name).read_bytes().replace(b"\0", b"").decode("latin1")
        newline, get, line = True, False, 1
        for m in TOKEN.finditer(text):
            kind, value = m.lastgroup or "", m.group()
            where = f"{name} line {line}"
            line += value.count("\n")
            if kind in ("space", "nl"):
                newline = newline or "\n" in value
                continue
            item: Any = value
            if kind == "num":
                base = {"#X": 16, "#B": 2}.get(value[:2].upper(), 8 if value[0] == "#" else 10)
                item = s16(int(value.lstrip("#").lstrip("XxBb") if base != 16 else value[2:], base))
            elif kind == "chr":
                kind, item = "num", unescape(value[1:-1])[0]
            elif kind == "str":
                item = unescape(value[1:-1])
            elif kind == "name":
                item = value.upper()
                if item in KEYWORDS:
                    kind = "op"
            elif kind == "tag":
                kind = "op"
                item = value[:2]
            if kind == "op":
                item = SAME.get(item, item)
            if get:
                file = item.decode()
                self.scan(file if "." in file else file + ".BCP")
                get = False
            elif item == "GET":
                get = True
            else:
                self.tokens.append((kind, item, newline, where))
            newline = False

    # --- helpers ---------------------------------------------------------

    @property
    def symbol(self) -> Any:
        """The operator or keyword, or the kind of any other token."""
        kind, value, _, _ = self.tokens[self.i]
        return value if kind == "op" else kind

    @property
    def newline(self) -> bool:
        return self.tokens[self.i][2]

    def next(self) -> Any:
        self.i += 1
        return self.tokens[self.i - 1][1]

    def accept(self, symbol: str) -> bool:
        if self.symbol == symbol:
            self.i += 1
            return True
        return False

    def expect(self, symbol: str) -> Any:
        if self.symbol != symbol:
            _, value, _, where = self.tokens[self.i]
            raise BcplError(f"{where}: {symbol} expected, not {value!r}")
        return self.next()

    # --- expressions -----------------------------------------------------

    def primary(self) -> Tree:
        kind, value, _, where = self.tokens[self.i]
        self.i += 1
        if kind in ("num", "str", "name"):
            return (kind, value)
        match value:
            case "TRUE":
                return ("num", -1)
            case "FALSE" | "?":
                return ("num", 0)
            case "(":
                e = self.expression()
                self.expect(")")
                return e
            case "VALOF":
                return ("valof", self.command())
            case "!" | "@":
                return ("rv" if value == "!" else "lv", self.expression(37))
            case "+":
                return self.expression(34)
            case "-":
                return ("neg", self.expression(34))
            case "~":
                return ("not", self.expression(24))
            case "ABS":
                return ("abs", self.expression(35))
            case "TABLE":
                return ("table", self.expressions())
        raise BcplError(f"{where}: error in expression at {value!r}")

    def expression(self, level: int = 0) -> Tree:
        a = self.primary()
        while True:
            op = self.symbol
            if op == "(" and not self.newline:
                self.next()
                args = [] if self.symbol == ")" else self.expressions()
                self.expect(")")
                a = ("call", a, args)
            elif (op == "!" and not self.newline or op == "%") and level < 40:
                self.next()
                b = self.expression(40)
                a = ("byte", a, b) if op == "%" else ("rv", ("+", a, b))
            elif op in BINARY and BINARY[op] > level:
                p = BINARY[op]
                self.next()
                if p == 30:
                    chain: list[Tree] = []
                    while True:
                        b = self.expression(30)
                        chain.append((op, a, b))
                        a, op = b, self.symbol
                        if BINARY.get(op) != 30:
                            break
                        self.next()
                    a = chain[0]
                    for c in chain[1:]:
                        a = ("&", a, c)
                elif op == "->":
                    b = self.expression()
                    self.expect(",")
                    a = ("->", a, b, self.expression())
                else:
                    a = (op, a, self.expression(30 if p == 25 else p))
            else:
                return a

    def expressions(self) -> list[Tree]:
        items = [self.expression()]
        while self.accept(","):
            items.append(self.expression())
        return items

    # --- declarations ----------------------------------------------------

    def constants(self) -> Tree:
        kind = self.next()
        self.expect("$(")
        items = []
        while not self.accept("$)"):
            name = self.expect("name")
            if not self.accept(":"):
                self.expect("=")
            items.append((name, self.expression()))
            self.accept(";")
        return (kind, items)

    def definition(self) -> Tree:
        name = self.expect("name")
        if self.accept("("):
            params = []
            while not self.accept(")"):
                params.append(self.expect("name"))
                self.accept(",")
            if self.accept("BE"):
                return ("routine", name, params, self.command())
            self.expect("=")
            return ("function", name, params, self.expression())
        names = [name]
        while self.accept(","):
            names.append(self.expect("name"))
        self.expect("=")
        values: list[Tree] = []
        while True:
            values.append(("vec", self.expression()) if self.accept("VEC") else self.expression())
            if not self.accept(","):
                return ("let", names, values)

    def program(self) -> list[Tree]:
        items: list[Tree] = []
        while self.symbol != "eof":
            if self.accept(";"):
                continue
            if self.symbol in ("MANIFEST", "GLOBAL", "STATIC"):
                items.append(self.constants())
            elif self.accept("SECTION") or self.accept("NEEDS"):
                self.next()
            else:
                if not self.accept("AND"):
                    self.expect("LET")
                items.append(self.definition())
        return items

    # --- commands --------------------------------------------------------

    def block(self) -> list[Tree]:
        items: list[Tree] = []
        while not self.accept("$)"):
            if self.accept(";"):
                continue
            if self.symbol in ("MANIFEST", "GLOBAL", "STATIC"):
                items.append(self.constants())
            elif self.accept("LET") or self.accept("AND"):
                items.append(self.definition())
            elif self.accept("CASE"):
                e = self.expression()
                self.expect(":")
                items.append(("case", e))
            elif self.accept("DEFAULT"):
                self.expect(":")
                items.append(("default",))
            else:
                items.append(self.command())
        return items

    def command(self) -> Tree:
        c = self.basic()
        while True:
            if self.accept("REPEAT"):
                c = ("repeat", c, ("num", -1))
            elif self.accept("REPEATWHILE"):
                c = ("repeat", c, self.expression())
            elif self.accept("REPEATUNTIL"):
                c = ("repeat", c, ("not", ("~=", self.expression(), ("num", 0))))
            else:
                return c

    def basic(self) -> Tree:
        op = self.symbol
        if op == "$(":
            self.next()
            return self.block()
        if op in ("IF", "UNLESS", "WHILE", "UNTIL", "TEST"):
            self.next()
            e = self.expression()
            self.accept("DO")
            c = self.command()
            if op == "TEST":
                self.expect("OR")
                return ("if", e, c, self.command())
            if op in ("UNLESS", "UNTIL"):
                e = ("=", e, ("num", 0))
            return ("while", e, c) if op in ("WHILE", "UNTIL") else ("if", e, c, None)
        if op == "FOR":
            self.next()
            name = self.expect("name")
            self.expect("=")
            a = self.expression()
            self.expect("TO")
            b = self.expression()
            by = self.expression() if self.accept("BY") else ("num", 1)
            self.accept("DO")
            return ("for", name, a, b, by, self.command())
        if op == "SWITCHON":
            self.next()
            e = self.expression()
            self.expect("INTO")
            return ("switchon", e, self.command())
        if op == "RESULTIS":
            self.next()
            return ("resultis", self.expression())
        if op in ("RETURN", "BREAK", "LOOP", "ENDCASE", "FINISH"):
            self.next()
            return (op,)
        where = self.tokens[self.i][3]
        targets = self.expressions()
        if self.accept(":="):
            values = self.expressions()
            return [("assign", t, v) for t, v in zip(targets, values, strict=True)]
        if len(targets) != 1 or targets[0][0] != "call":
            raise BcplError(f"{where}: this is not a command")
        return ("call", *targets[0][1:])


class Translator:
    """Turns the trees into Python source. A local variable is a Python variable,
    unless the procedure uses @; then all its variables are in the BCPL store."""

    def __init__(self, machine: Machine) -> None:
        self.machine = machine
        self.lines: list[str] = []
        self.depth = 0
        self.scope: list[tuple[str, tuple[str, Any]]] = []
        self.count = 0
        self.locals: list[str] = []
        self.stored = False
        self.frame = 0
        self.switches: list[str] = []    # what BREAK and LOOP are inside of

    def emit(self, line: str) -> None:
        self.lines.append("    " * self.depth + line)

    def unique(self, name: str) -> str:
        self.count += 1
        return re.sub(r"\W", "_", name) + f"_{self.count}"

    def lookup(self, name: str) -> tuple[str, Any]:
        for n, meaning in reversed(self.scope):
            if n == name:
                return meaning
        raise BcplError(f"{name} is not declared")

    # --- expressions -----------------------------------------------------

    def constant(self, t: Tree) -> int:
        return int(eval(self.expr(t), {"s16": s16, "divide": divide, "abs": abs}))

    def store(self, t: Tree) -> str:
        """The place that t denotes, as something Python can assign to."""
        if t[0] == "name":
            kind, value = self.lookup(t[1])
            if kind == "local":
                return str(value)
            if kind == "store":
                return f"M[{value}]"
        elif t[0] == "rv":
            return f"M[{self.expr(t[1])} & 32767]"
        raise BcplError(f"{t} can not be assigned to")

    def expr(self, t: Tree) -> str:
        op = t[0]
        if op == "num":
            return str(t[1])
        if op == "str":
            return str(self.machine.string(t[1]))
        if op == "name":
            kind, value = self.lookup(t[1])
            return str(value) if kind in ("manifest", "function") else self.store(t)
        if op == "rv":
            return self.store(t)
        if op == "lv":
            if t[1][0] == "rv":
                return self.expr(t[1][1])
            place = self.store(t[1])
            if not place.startswith("M["):
                raise BcplError(f"internal: {t} is not in store")
            return f"({place[2:-1]})"
        if op == "byte":
            return f"getbyte({self.expr(t[1])}, {self.expr(t[2])})"
        if op == "valof":
            return self.valof(t[1])
        if op == "call":
            return f"{self.expr(t[1])}({', '.join(self.expr(a) for a in t[2])})"
        if op == "table":
            return str(self.machine.static([self.constant(e) for e in t[1]]))
        if op == "->":
            return f"({self.expr(t[2])} if {self.test(t[1])} else {self.expr(t[3])})"
        if op in ("=", "~=", "<", ">", "<=", ">=") or op in "&|" and self.boolean(t):
            return f"(-1 if {self.test(t)} else 0)"
        a = self.expr(t[1])
        if op == "neg":
            return f"s16(-{a})"
        if op == "not":
            return f"(~{a})"
        if op == "abs":
            return f"s16(abs({a}))"
        b = self.expr(t[2])
        if op in ("+", "-", "*"):
            return f"(({a} {op} {b} + 32768 & 65535) - 32768)"
        if op in ("/", "REM"):
            return f"divide({a}, {b})[{int(op == 'REM')}]"
        if op == "<<":
            return f"s16({a} << min({b} & 65535, 16))"
        if op == ">>":
            return f"s16(({a} & 65535) >> min({b} & 65535, 16))"
        return {"&": f"({a} & {b})", "|": f"({a} | {b})", "NEQV": f"({a} ^ {b})",
                "EQV": f"(~({a} ^ {b}))"}[op]

    def boolean(self, t: Tree) -> bool:
        return (t[0] in ("=", "~=", "<", ">", "<=", ">=") or
                t[0] in ("&", "|") and self.boolean(t[1]) and self.boolean(t[2]))

    def test(self, t: Tree) -> str:
        op = t[0]
        if op in ("=", "~=", "<", ">", "<=", ">="):
            return f"({self.expr(t[1])} { {'=': '==', '~=': '!='}.get(op, op) } {self.expr(t[2])})"
        if op == "not":
            return f"(not {self.test(t[1])})"
        if op in ("&", "|"):
            return f"({self.test(t[1])} {'and' if op == '&' else 'or'} {self.test(t[2])})"
        return f"({self.expr(t)} != 0)"

    def valof(self, body: Tree) -> str:
        name = self.unique("valof")
        self.emit(f"def {name}():")
        self.depth += 1
        at = len(self.lines)
        self.emit("")
        known = len(self.locals)
        switches, self.switches = self.switches, []
        self.command(body)
        self.switches = switches
        own = self.locals[known:]
        del self.locals[known:]
        outer = [v for v in self.locals if v not in own]
        self.lines[at] = "    " * self.depth + (
            f"nonlocal {', '.join(outer)}" if outer and self.in_function else "pass")
        self.depth -= 1
        return f"{name}()"

    # --- procedures ------------------------------------------------------

    in_function = False

    def uses_store(self, t: Tree) -> bool:
        """Does it contain @ or VEC (outside inner procedures)?"""
        if isinstance(t, list):
            return any(self.uses_store(x) for x in t)
        if not isinstance(t, tuple) or t[0] in ("function", "routine"):
            return False
        return t[0] in ("lv", "vec") or any(self.uses_store(x) for x in t[1:])

    def procedure(self, t: Tree, name: str) -> None:
        _, _, params, body = t
        saved = (self.locals, self.stored, self.frame, self.in_function, self.switches)
        scope = len(self.scope)
        self.locals, self.frame, self.in_function, self.switches = [], 0, True, []
        self.stored = self.uses_store(body)
        args = [self.unique(p) for p in params]
        self.emit(f"def {name}({''.join(a + '=0, ' for a in args)}*_):")
        self.depth += 1
        if self.stored:
            self.emit("P = R.p")
            self.emit("try:")
            self.depth += 1
            at = len(self.lines)
            self.emit("")
        for p, a in zip(params, args, strict=True):
            place = self.local(p)
            if place != a:
                self.emit(f"{place} = {a}")
        if t[0] == "routine":
            self.command(body)
            self.emit("return 0")
        elif body[0] == "valof":
            self.command(body[1])
        else:
            self.emit(f"return {self.expr(body)}")
        if self.stored:
            self.lines[at] = "    " * self.depth + f"R.p = P + {self.frame}"
            self.depth -= 1
            self.emit("finally:")
            self.emit("    R.p = P")
        self.depth -= 1
        del self.scope[scope:]
        self.locals, self.stored, self.frame, self.in_function, self.switches = saved

    def local(self, name: str) -> str:
        if self.stored:
            place = f"M[P + {self.frame}]"
            self.scope.append((name, ("store", f"P + {self.frame}")))
            self.frame += 1
            return place
        variable = self.unique(name)
        self.locals.append(variable)
        self.scope.append((name, ("local", variable)))
        return variable

    # --- declarations and commands ---------------------------------------

    def constants(self, t: Tree) -> None:
        for name, e in t[1]:
            value = self.constant(e)
            if t[0] == "MANIFEST":
                self.scope.append((name, ("manifest", value)))
            elif t[0] == "GLOBAL":
                self.scope.append((name, ("store", value + GLOBALS)))
            else:
                self.scope.append((name, ("store", self.machine.static([value]))))

    def declare(self, items: list[Tree]) -> None:
        """Procedures may be used before their definition."""
        for t in items:
            if t[0] in ("function", "routine"):
                old = [m for n, m in self.scope if n == t[1]]
                if not (old and old[-1][0] == "store"):
                    self.scope.append((t[1], ("function", self.unique(t[1]))))

    def block(self, items: list[Tree]) -> None:
        scope = len(self.scope)
        declared = False
        self.emit("pass")
        for i, t in enumerate(items):
            if isinstance(t, tuple) and t[0] in ("function", "routine"):
                if not declared:
                    self.declare([x for x in items[i:] if isinstance(x, tuple)])
                    declared = True
                self.procedure(t, self.lookup(t[1])[1])
            elif isinstance(t, tuple) and t[0] in ("MANIFEST", "GLOBAL", "STATIC"):
                self.constants(t)
            elif isinstance(t, tuple) and t[0] == "let":
                values = []
                for v in t[2]:
                    if v[0] == "vec":
                        values.append(f"P + {self.frame}")
                        self.frame += self.constant(v[1]) + 1
                    else:
                        values.append(self.expr(v))
                for name, value in zip(t[1], values, strict=True):
                    at = len(self.lines)
                    self.emit(f"{self.local(name)} = {value}")
                    assert len(self.lines) == at + 1
            else:
                self.command(t)
        del self.scope[scope:]

    def body(self, t: Tree) -> None:
        self.depth += 1
        self.block(t if isinstance(t, list) else [t])
        self.depth -= 1

    def command(self, t: Tree) -> None:
        if isinstance(t, list):
            self.block(t)
            return
        op = t[0]
        if op == "assign":
            value = self.expr(t[2])
            if t[1][0] == "byte":
                self.emit(f"putbyte({self.expr(t[1][1])}, {self.expr(t[1][2])}, {value})")
            else:
                self.emit(f"{self.store(t[1])} = {value}")
        elif op == "call":
            self.emit(self.expr(t))
        elif op == "if":
            self.emit(f"if {self.test(t[1])}:")
            self.body(t[2])
            if t[3]:
                self.emit("else:")
                self.body(t[3])
        elif op in ("while", "repeat"):
            condition = self.test(t[1] if op == "while" else t[2])
            flag = self.unique("again")
            if op == "repeat":
                self.emit(f"{flag} = False")
                condition = f"not {flag} or {condition}"
            self.emit(f"while {condition}:")
            if op == "repeat":
                self.emit(f"    {flag} = True")
            self.loop(t[2] if op == "while" else t[1])
        elif op == "for":
            scope = len(self.scope)
            limit, start, by = self.unique("limit"), self.expr(t[2]), self.constant(t[4])
            self.emit(f"{limit} = {self.expr(t[3])}")
            v = self.local(t[1])
            self.emit(f"{v} = {start} - {by}")
            self.emit("while True:")
            self.emit(f"    {v} += {by}")
            self.emit(f"    if {v} {'>' if by > 0 else '<'} {limit}: break")
            self.loop(t[5])
            del self.scope[scope:]
        elif op == "switchon":
            self.switchon(t)
        elif op == "resultis":
            self.emit(f"return {self.expr(t[1])}")
        elif op == "RETURN":
            self.emit("return 0")
        elif op == "FINISH":
            self.emit("R.stop()")
        elif op == "ENDCASE":
            self.emit("break")
        elif op in ("BREAK", "LOOP"):
            if self.switches and self.switches[-1]:
                self.emit(f"{self.switches[-1]} = {1 if op == 'BREAK' else 2}")
                self.emit("break")
            else:
                self.emit("break" if op == "BREAK" else "continue")
        else:
            raise BcplError(f"{op} is not supported here")

    def loop(self, body: Tree) -> None:
        self.switches.append("")
        self.body(body)
        self.switches.pop()

    def switchon(self, t: Tree) -> None:
        """Each part between CASE labels is guarded by 'if start <= part', so that one
        runs into the next. A loop that runs once lets ENDCASE be a Python break."""
        items = t[2] if isinstance(t[2], list) else [t[2]]
        parts: list[list[Tree]] = [[]]
        cases: dict[int, int] = {}
        default = 0
        for item in items:
            if isinstance(item, tuple) and item[0] in ("case", "default"):
                if parts[-1]:
                    parts.append([])
                if item[0] == "case":
                    cases[self.constant(item[1])] = len(parts) - 1
                else:
                    default = len(parts) - 1
            else:
                parts[-1].append(item)
        if not default and not any(isinstance(i, tuple) and i[0] == "default" for i in items):
            default = len(parts)
        start, leave = self.unique("start"), self.unique("leave")
        inner = [s for s in self.switches[-1:] if s]
        self.emit(f"{start} = {cases}.get({self.expr(t[1])}, {default})")
        self.emit(f"{leave} = 0")
        self.emit("while True:")
        self.depth += 1
        self.switches.append(leave)
        for n, part in enumerate(parts):
            self.emit(f"if {start} <= {n}:")
            self.body(part)
        self.switches.pop()
        self.emit("break")
        self.depth -= 1
        if self.switches:
            if inner:
                self.emit(f"if {leave}: {inner[0]} = {leave}; break")
            else:
                self.emit(f"if {leave} == 1: break")
                self.emit(f"if {leave} == 2: continue")


def divide(a: int, b: int) -> tuple[int, int]:
    if b == 0:
        raise BcplError("division by zero")
    q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
    return s16(q), s16(a - q * b)


GLOBALS = 512                           # word address of the global vector


class Stopped(Exception):
    """STOP was called."""


class Machine:
    """The store, and the routines that BCPLRT.MAC provides on a PDP-11."""

    def __init__(self, directory: Path, lines: list[str], stdin: str = "") -> None:
        self.M: list[Any] = [0] * 32768
        self.directory = directory
        self.command_lines = lines
        self.stdin = stdin
        self.output: list[str] = []
        self.p = 28000                  # variables that have an address
        self.free = 940                 # string constants and static variables
        self.channels: dict[int, tuple[Path, bytearray]] = {}
        self.position: dict[int, int] = {}
        self.code = 0
        routines: dict[int, Callable[..., Any]] = {
            2: self.stop, 3: self.abort, 7: self.rdch, 8: self.unrdch, 9: self.wrch, 12: self.csi,
            13: self.openin, 14: self.openout, 15: self.closech, 16: self.readblock,
            17: self.writeblock, 18: self.muldiv, 20: self.delfile,
            22: self.purgech}
        for number, routine in routines.items():
            self.M[GLOBALS + number] = routine
        for number, stream in ((30, 920), (31, 930), (35, 920), (36, 930)):
            self.M[GLOBALS + number] = stream
            self.M[stream] = -1

    def static(self, words: list[int]) -> int:
        at = self.free
        self.M[at:at + len(words)] = words
        self.free += len(words)
        return at

    def string(self, text: bytes) -> int:
        raw = bytes([len(text)]) + text + b"\0"
        return self.static([s16(raw[i] | raw[i + 1] << 8) for i in range(0, len(raw) - 1, 2)])

    def getbyte(self, s: int, i: int) -> int:
        return int(self.M[(s + (i >> 1)) & 32767] >> 8 * (i & 1)) & 255

    def putbyte(self, s: int, i: int, ch: int) -> None:
        at = (s + (i >> 1)) & 32767
        old = self.M[at]
        self.M[at] = s16(old & 255 | (ch & 255) << 8 if i & 1 else old & ~255 | ch & 255)

    # --- library ---------------------------------------------------------

    def stop(self, code: int = 0) -> None:
        self.code = code
        raise Stopped

    def abort(self, message: int) -> None:
        text = "".join(chr(self.getbyte(message, i + 1)) for i in range(self.getbyte(message, 0)))
        self.output.append(f"?BCPL-F-{text}\n")
        self.stop(1)

    def rdch(self) -> int:
        s = self.M[GLOBALS + 30]
        if self.M[s + 4]:
            self.M[s + 4] = 0
            return int(self.M[s + 5])
        channel, ch = self.M[s], -1
        if channel < 0:
            if self.stdin:
                ch, self.stdin = ord(self.stdin[0]), self.stdin[1:]
        else:
            data, at = self.channels[channel][1], self.position[channel]
            while at < len(data) and data[at] in (0, 13):
                at += 1
            if at < len(data):
                ch = data[at] & 127
            self.position[channel] = at + 1
        self.M[s + 5] = ch
        return ch

    def unrdch(self) -> None:
        self.M[self.M[GLOBALS + 30] + 4] = 1

    def wrch(self, ch: int) -> None:
        channel = self.M[self.M[GLOBALS + 31]]
        if channel < 0:
            self.output.append(chr(ch & 127))
        else:
            self.channels[channel][1].extend(b"\r\n" if ch == 10 else bytes([ch & 255]))

    def csi(self, string: int, v: int, inext: int, outext: int) -> int:
        self.M[v:v + 44] = [0] * 44
        if string:
            sides = ["", "".join(chr(self.getbyte(string, i + 1))
                                 for i in range(self.getbyte(string, 0)))]
        else:
            if not self.command_lines:
                self.stop()
            left, equals, right = self.command_lines.pop(0).upper().partition("=")
            sides = [left, right] if equals else ["", left]
        for names, at, size, ext in ((sides[0], 0, 5, outext), (sides[1], 15, 4, inext)):
            for i, name in enumerate(filter(None, names.split(","))):
                device, colon, rest = name.rpartition(":")
                stem, dot, kind = rest.partition(".")
                self.M[v + at + i * size:v + at + i * size + 4] = [s16(w) for w in (
                    to_rad50(device if colon else "DK"), to_rad50(stem[:3]), to_rad50(stem[3:]),
                    to_rad50(kind) if dot else ext)]
        return -1

    def path(self, spec: int) -> Path:
        words = [from_rad50(w & 65535).strip() for w in self.M[spec + 1:spec + 4]]
        return self.directory / f"{words[0]}{words[1]}.{words[2]}"

    def openin(self, channel: int, spec: int) -> int:
        path = self.path(spec)
        if not path.exists():
            return -1
        data = bytearray(path.read_bytes())
        self.channels[channel], self.position[channel] = (path, data), 0
        return -(-len(data) // 512)

    def openout(self, channel: int, spec: int, *_: int) -> int:
        self.channels[channel], self.position[channel] = (self.path(spec), bytearray()), 0
        return 1000

    def closech(self, channel: int) -> None:
        path, data = self.channels.pop(channel)
        data.extend(bytes(-len(data) % 512))
        path.write_bytes(data)

    def purgech(self, channel: int) -> None:
        self.channels.pop(channel, None)

    def readblock(self, channel: int, buffer: int, block: int, words: int) -> int:
        data = self.channels[channel][1][block * 512:block * 512 + words * 2]
        if not data:
            return -1
        data = data + bytes(len(data) % 2)
        self.M[buffer:buffer + len(data) // 2] = [
            s16(data[i] | data[i + 1] << 8) for i in range(0, len(data), 2)]
        return len(data) // 2

    def writeblock(self, channel: int, buffer: int, block: int, words: int) -> int:
        data = self.channels[channel][1]
        data.extend(bytes(max(0, block * 512 - len(data))))
        data[block * 512:block * 512 + words * 2] = b"".join(
            (w & 65535).to_bytes(2, "little") for w in self.M[buffer:buffer + words])
        return -1

    def muldiv(self, a: int, b: int, c: int) -> int:
        q, r = divide_long(a * b, c)
        self.M[GLOBALS + 32] = r
        return q

    def delfile(self, _channel: int, spec: int) -> int:
        path = self.path(spec)
        if not path.exists():
            return -1
        path.unlink()
        return 0


def divide_long(a: int, b: int) -> tuple[int, int]:
    if b == 0:
        raise BcplError("division by zero")
    q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
    return s16(q), s16(a - q * b)


def run(directory: Path, programs: list[str], lines: list[str],
        stdin: str = "") -> tuple[int, str]:
    """Run START() of the programs together with the library. Returns the code
    given to STOP and the text written to the terminal."""
    sys.setrecursionlimit(20000)
    machine = Machine(directory, lines, stdin)
    translator = Translator(machine)
    values: dict[str, Any] = {"M": machine.M, "R": machine, "s16": s16, "divide": divide,
                              "getbyte": machine.getbyte, "putbyte": machine.putbyte}
    for name in ["BLIB.BCP", *programs]:
        items = Parser(directory, name).program()
        translator.scope.clear()
        for t in items:
            if t[0] in ("MANIFEST", "GLOBAL", "STATIC"):
                translator.constants(t)
        translator.declare(items)
        for t in items:
            if t[0] in ("function", "routine"):
                kind, value = translator.lookup(t[1])
                own = translator.unique(t[1]) if kind == "store" else value
                translator.procedure(t, own)
                if kind == "store":
                    translator.emit(f"M[{value}] = {own}")
    machine.M[GLOBALS + 33] = 2 * machine.free
    exec(compile("\n".join(translator.lines), "<bcpl>", "exec"), values)
    try:
        machine.M[GLOBALS + 1]()
    except Stopped:
        pass
    return machine.code, "".join(machine.output)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a BCPL program without a PDP-11.")
    parser.add_argument("-l", "--line", action="append", default=[])
    parser.add_argument("directory", type=Path)
    parser.add_argument("programs", nargs="+")
    args = parser.parse_args()
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    code, output = run(args.directory, args.programs, args.line, stdin)
    print(output, end="")
    return code


if __name__ == "__main__":
    sys.exit(main())
