"""Lexer and parser for the extensible CSRA Script source language.

This is a CSRA-owned grammar. It deliberately does not use Python's parser or
execute Python source. The existing focus-rule syntax remains implemented in
``pluginlang`` and can coexist with this language in extension packages.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass


class ScriptSyntaxError(ValueError):
    """A source file does not follow the CSRA Script grammar."""


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    column: int


_TOKEN_RE = re.compile(
    r"(?P<space>[ \t\r]+)|"
    r"(?P<newline>\n)|"
    r"(?P<comment>\#[^\n]*|--[^\n]*)|"
    r"(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')|"
    r"(?P<number>(?:\d+\.\d+|\d+))|"
    r"(?P<identifier>[A-Za-z_][A-Za-z0-9_]*)|"
    r"(?P<operator>\.\.|==|!=|<=|>=|&&|\|\||[+*/%<>=!.-])|"
    r"(?P<punctuation>[(){};,])"
)


def tokenize(source: str) -> list[Token]:
    if not isinstance(source, str):
        raise ScriptSyntaxError("CSRA Script source must be text")
    result = []
    offset = 0
    line = 1
    column = 1
    while offset < len(source):
        match = _TOKEN_RE.match(source, offset)
        if match is None:
            char = source[offset]
            raise ScriptSyntaxError(f"Line {line}:{column}: unexpected character {char!r}")
        kind = match.lastgroup
        value = match.group()
        if kind == "newline":
            result.append(Token("newline", value, line, column))
            line += 1
            column = 1
        else:
            if kind not in {"space", "comment"}:
                result.append(Token(kind, value, line, column))
            column += len(value)
        offset = match.end()
    result.append(Token("eof", "", line, column))
    return result


class Parser:
    """Recursive-descent statement parser with a Pratt expression parser."""

    def __init__(self, source: str):
        self.tokens = tokenize(source)
        self.index = 0
        self.functions = {}
        self.handlers = {}
        self.initializers = []

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def _advance(self) -> Token:
        token = self.current
        if token.kind != "eof":
            self.index += 1
        return token

    def _skip_newlines(self) -> None:
        while self.current.kind == "newline":
            self._advance()

    def _accept(self, value: str) -> bool:
        if self.current.value == value:
            self._advance()
            return True
        return False

    def _expect(self, value: str) -> Token:
        if self.current.value != value:
            self._error(f"expected {value!r}")
        return self._advance()

    def _expect_kind(self, kind: str, what: str) -> Token:
        if self.current.kind != kind:
            self._error(f"expected {what}")
        return self._advance()

    def _error(self, message: str):
        token = self.current
        raise ScriptSyntaxError(f"Line {token.line}:{token.column}: {message}")

    def parse(self) -> dict:
        while self.current.kind != "eof":
            self._skip_newlines()
            if self.current.kind == "eof":
                break
            if self._accept("function"):
                self._parse_function()
            elif self._accept("on"):
                self._parse_handler()
            else:
                self.initializers.append(self._parse_statement())
            self._finish_statement()
        if not self.handlers and not self.initializers and not self.functions:
            raise ScriptSyntaxError("A CSRA Script file cannot be empty")
        return {
            "script_kind": "csra-script",
            "functions": self.functions,
            "handlers": self.handlers,
            "initializers": self.initializers,
        }

    def _parse_function(self) -> None:
        name = self._expect_kind("identifier", "function name")
        if name.value in self.functions:
            self._error(f"function {name.value!r} is already declared")
        params = self._parse_parameters()
        body = self._parse_block()
        self.functions[name.value] = {"parameters": params, "body": body, "line": name.line}

    def _parse_handler(self) -> None:
        event = self._expect_kind("identifier", "event name")
        event_name = event.value.casefold()
        if event_name in self.handlers:
            self._error(f"event handler {event_name!r} is already declared")
        params = self._parse_parameters(optional=True)
        if len(params) > 1:
            self._error("event handlers accept at most one parameter")
        self.handlers[event_name] = {
            "parameter": params[0] if params else "event",
            "body": self._parse_block(),
            "line": event.line,
        }

    def _parse_parameters(self, optional=False) -> list[str]:
        self._skip_newlines()
        if optional and not self._accept("("):
            return []
        if not optional:
            self._expect("(")
        params = []
        self._skip_newlines()
        while self.current.value != ")":
            name = self._expect_kind("identifier", "parameter name")
            if name.value in params:
                self._error(f"duplicate parameter {name.value!r}")
            params.append(name.value)
            self._skip_newlines()
            if not self._accept(","):
                break
            self._skip_newlines()
        self._expect(")")
        return params

    def _parse_block(self) -> list[dict]:
        self._skip_newlines()
        self._expect("{")
        body = []
        self._skip_newlines()
        while self.current.value != "}":
            if self.current.kind == "eof":
                self._error("unterminated block; expected '}'")
            if self._accept("function") or self._accept("on"):
                self._error("functions and event handlers must be declared at file scope")
            body.append(self._parse_statement())
            self._finish_statement()
            self._skip_newlines()
        self._expect("}")
        return body

    def _finish_statement(self) -> None:
        if self._accept(";"):
            self._skip_newlines()
        elif self.current.kind == "newline":
            self._skip_newlines()
        elif self.current.kind != "eof" and self.current.value != "}":
            self._error("expected a newline or ';' after statement")

    def _parse_statement(self) -> dict:
        token = self.current
        if self._accept("let") or self._accept("var"):
            name = self._expect_kind("identifier", "variable name")
            self._expect("=")
            return {"type": "declare", "name": name.value, "value": self._expression(), "line": token.line}
        if self._accept("if"):
            condition = self._parenthesized_expression()
            body = self._parse_block()
            self._skip_newlines()
            alternate = []
            if self._accept("else"):
                alternate = self._parse_block()
            return {"type": "if", "condition": condition, "body": body, "else": alternate, "line": token.line}
        if self._accept("while"):
            condition = self._parenthesized_expression()
            body = self._parse_block()
            return {"type": "while", "condition": condition, "body": body, "line": token.line}
        if self._accept("return"):
            if self.current.kind in {"newline", "eof"} or self.current.value in {";", "}"}:
                value = {"type": "literal", "value": None, "line": token.line}
            else:
                value = self._expression()
            return {"type": "return", "value": value, "line": token.line}
        expression = self._expression()
        if self._accept("="):
            if expression["type"] not in {"name", "property"}:
                self._error("assignment target must be a variable or property")
            return {"type": "assign", "target": expression, "value": self._expression(), "line": token.line}
        return {"type": "expression", "value": expression, "line": token.line}

    def _parenthesized_expression(self) -> dict:
        self._expect("(")
        self._skip_newlines()
        expression = self._expression()
        self._skip_newlines()
        self._expect(")")
        return expression

    _PRECEDENCE = {
        "||": 1,
        "or": 1,
        "&&": 2,
        "and": 2,
        "==": 3,
        "!=": 3,
        "<": 4,
        "<=": 4,
        ">": 4,
        ">=": 4,
        "+": 5,
        "-": 5,
        "..": 5,
        "*": 6,
        "/": 6,
        "%": 6,
    }

    def _expression(self, minimum=0) -> dict:
        token = self._advance()
        if token.kind == "number":
            value = float(token.value) if "." in token.value else int(token.value)
            left = {"type": "literal", "value": value, "line": token.line}
        elif token.kind == "string":
            try:
                value = ast.literal_eval(token.value)
            except (ValueError, SyntaxError) as error:
                raise ScriptSyntaxError(f"Line {token.line}: invalid string literal") from error
            left = {"type": "literal", "value": value, "line": token.line}
        elif token.kind == "identifier":
            keyword = token.value.casefold()
            if keyword in {"true", "false", "null", "nothing"}:
                value = {"true": True, "false": False, "null": None, "nothing": None}[keyword]
                left = {"type": "literal", "value": value, "line": token.line}
            elif keyword in {"not"} or token.value == "!":
                left = {"type": "unary", "operator": "!", "value": self._expression(7), "line": token.line}
            else:
                left = {"type": "name", "name": token.value, "line": token.line}
        elif token.value in {"!", "-"}:
            left = {"type": "unary", "operator": token.value, "value": self._expression(7), "line": token.line}
        elif token.value == "(":
            left = self._expression()
            self._skip_newlines()
            self._expect(")")
        else:
            self._error_at(token, "expected an expression")

        while True:
            if self.current.value == "." and 8 >= minimum:
                self._advance()
                name = self._expect_kind("identifier", "property name")
                left = {"type": "property", "object": left, "name": name.value, "line": name.line}
                continue
            if self.current.value == "(" and 8 >= minimum:
                left = self._parse_call(left)
                continue
            operator = self.current.value.casefold()
            precedence = self._PRECEDENCE.get(operator, -1)
            if precedence < minimum:
                break
            self._advance()
            right = self._expression(precedence + 1)
            left = {"type": "binary", "operator": operator, "left": left, "right": right, "line": token.line}
        return left

    def _parse_call(self, callee: dict) -> dict:
        token = self._expect("(")
        args = []
        self._skip_newlines()
        while self.current.value != ")":
            args.append(self._expression())
            self._skip_newlines()
            if not self._accept(","):
                break
            self._skip_newlines()
        self._expect(")")
        return {"type": "call", "callee": callee, "arguments": args, "line": token.line}

    @staticmethod
    def _error_at(token: Token, message: str):
        raise ScriptSyntaxError(f"Line {token.line}:{token.column}: {message}")


def parse_script(source: str) -> dict:
    """Parse CSRA Script v2 source into a plain, serializable syntax tree."""
    return Parser(source).parse()


class _ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class _ScriptCallable:
    """Opaque call target; script property access cannot inspect host callables."""

    __slots__ = ("_callback",)

    def __init__(self, callback):
        self._callback = callback

    def invoke(self, arguments):
        return self._callback(*arguments)


class ScriptRuntime:
    """Execute a parsed CSRA Script program with injected versioned APIs."""

    def __init__(self, program: dict, api: dict | None = None):
        self.program = program
        self.api = dict(api or {})
        self.globals: dict[str, object] = {}
        self._steps = 0
        self._initialized = False
        self._initialization_error = None

    def initialize(self, api: dict | None = None) -> None:
        """Run top-level declarations once with the current public APIs."""
        if api is not None:
            self.api = dict(api)
        if self._initialized:
            return
        if self._initialization_error is not None:
            raise RuntimeError(
                "CSRA Script initialization previously failed"
            ) from self._initialization_error
        self._steps = 0
        try:
            self._run_block(self.program["initializers"], self.globals)
        except Exception as error:
            self._initialization_error = error
            raise
        self._initialized = True

    def dispatch(self, event_name: str, event: dict, api: dict | None = None) -> None:
        handler = self.program["handlers"].get(event_name.casefold())
        if handler is None:
            return
        if api is not None:
            self.api = dict(api)
        self.initialize()
        parameter = handler["parameter"]
        missing = object()
        previous = self.globals.get(parameter, missing)
        self.globals[parameter] = event
        self._steps = 0
        try:
            try:
                self._run_block(handler["body"], self.globals)
            except _ReturnSignal:
                return
        finally:
            if previous is missing:
                self.globals.pop(parameter, None)
            else:
                self.globals[parameter] = previous

    def _tick(self, line: int) -> None:
        self._steps += 1
        if self._steps > 1_000_000:
            raise RuntimeError(f"Line {line}: script exceeded one million execution steps")

    def _run_block(self, statements: list[dict], scope: dict[str, object]):
        for statement in statements:
            self._tick(statement["line"])
            kind = statement["type"]
            if kind == "declare":
                scope[statement["name"]] = self._eval(statement["value"], scope)
            elif kind == "assign":
                value = self._eval(statement["value"], scope)
                target = statement["target"]
                if target["type"] == "name":
                    if target["name"] not in scope and target["name"] not in self.globals:
                        raise NameError(f"Line {statement['line']}: unknown variable {target['name']!r}")
                    if target["name"] in scope:
                        scope[target["name"]] = value
                    else:
                        self.globals[target["name"]] = value
                else:
                    owner = self._eval(target["object"], scope)
                    if isinstance(owner, dict):
                        owner[target["name"]] = value
                    else:
                        raise AttributeError(
                            f"Line {statement['line']}: this API property cannot be assigned"
                        )
            elif kind == "expression":
                self._eval(statement["value"], scope)
            elif kind == "if":
                branch = statement["body"] if self._eval(statement["condition"], scope) else statement["else"]
                self._run_block(branch, scope)
            elif kind == "while":
                while self._eval(statement["condition"], scope):
                    self._tick(statement["line"])
                    self._run_block(statement["body"], scope)
            elif kind == "return":
                raise _ReturnSignal(self._eval(statement["value"], scope))

    def _eval(self, expression: dict, scope: dict[str, object]):
        kind = expression["type"]
        if kind == "literal":
            return expression["value"]
        if kind == "name":
            name = expression["name"]
            if name in scope:
                return scope[name]
            if name in self.globals:
                return self.globals[name]
            if name in self.api:
                value = self.api[name]
                return _ScriptCallable(value) if callable(value) else value
            if name in self.program["functions"]:
                return ("csra_function", name)
            if name in {"true", "false", "null"}:
                return {"true": True, "false": False, "null": None}[name]
            raise NameError(f"Line {expression['line']}: unknown name {name!r}")
        if kind == "property":
            owner = self._eval(expression["object"], scope)
            name = expression["name"]
            if isinstance(owner, dict):
                if name not in owner:
                    raise AttributeError(f"Line {expression['line']}: unknown property {name!r}")
                value = owner[name]
                return _ScriptCallable(value) if callable(value) else value
            if isinstance(owner, _ScriptCallable):
                raise AttributeError("CSRA Script cannot inspect host callables")
            from csra.api.v1.reader import ReaderAPIAdapter

            if isinstance(owner, ReaderAPIAdapter):
                if name == "api_version":
                    return owner.api_version
                if name not in {
                    "speak", "stop_speech", "play_sound", "beep",
                    "get_setting", "set_setting", "bind_gesture",
                }:
                    raise AttributeError(f"Line {expression['line']}: unknown reader API member {name!r}")
                return _ScriptCallable(getattr(owner, name))
            raise AttributeError(f"Line {expression['line']}: property access is unavailable")
        if kind == "call":
            function = self._eval(expression["callee"], scope)
            arguments = [self._eval(argument, scope) for argument in expression["arguments"]]
            if isinstance(function, _ScriptCallable):
                return function.invoke(arguments)
            if isinstance(function, tuple) and function[:1] == ("csra_function",):
                name = function[1]
                declaration = self.program["functions"][name]
                if len(arguments) != len(declaration["parameters"]):
                    raise TypeError(f"Line {expression['line']}: {name} expects {len(declaration['parameters'])} arguments")
                local = dict(zip(declaration["parameters"], arguments))
                try:
                    self._run_block(declaration["body"], local)
                except _ReturnSignal as result:
                    return result.value
                return None
            raise TypeError(f"Line {expression['line']}: value is not callable")
        if kind == "unary":
            value = self._eval(expression["value"], scope)
            return not value if expression["operator"] == "!" else -value
        if kind == "binary":
            left = self._eval(expression["left"], scope)
            operator = expression["operator"]
            if operator in {"&&", "and"}:
                return left and self._eval(expression["right"], scope)
            if operator in {"||", "or"}:
                return left or self._eval(expression["right"], scope)
            right = self._eval(expression["right"], scope)
            operations = {
                "+": lambda: left + right,
                "..": lambda: str(left) + str(right),
                "-": lambda: left - right,
                "*": lambda: left * right,
                "/": lambda: left / right,
                "%": lambda: left % right,
                "==": lambda: left == right,
                "!=": lambda: left != right,
                "<": lambda: left < right,
                "<=": lambda: left <= right,
                ">": lambda: left > right,
                ">=": lambda: left >= right,
            }
            return operations[operator]()
        raise RuntimeError(f"Unknown CSRA Script expression kind: {kind}")
