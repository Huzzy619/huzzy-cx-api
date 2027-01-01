"""Boolean expressions over state and node paths. No calls and no eval."""


class ExprError(Exception):
    """The expression is not in the published grammar."""


def compile_expression(source: str):
    text = (source or "").strip()
    if not text:
        raise ExprError("Expression is empty.")
    if "__" in text:
        raise ExprError("Attribute escapes are not allowed.")

    parser = _Parser(_tokenize(text))
    node = parser.parse_or()

    if parser.peek()[0] != "end":
        raise ExprError("Unexpected input.")
    if node[0] not in {"cmp", "and", "or", "not"}:
        raise ExprError("Expression must be a condition.")

    return node


def evaluate(source: str, state: dict) -> bool:
    return bool(_eval(compile_expression(source), state or {}))


def _tokenize(source: str) -> list[tuple]:
    """Split a condition into tokens, refusing anything outside the small language.

    Conditions are written by customers, so this is a security boundary: string
    escapes and names starting with ``_`` are not allowed.
    """

    tokens: list[tuple] = []
    index = 0
    size = len(source)
    while index < size:
        char = source[index]
        if char.isspace():
            index += 1
            continue

        if char == '"':
            index += 1
            buffer: list[str] = []

            while index < size and source[index] != '"':
                if source[index] == "\\":
                    raise ExprError("Escapes are not allowed.")

                buffer.append(source[index])
                index += 1

            if index >= size:
                raise ExprError("Unclosed string.")

            index += 1
            tokens.append(("str", "".join(buffer)))
            continue

        if char.isdigit():
            start = index
            index += 1
            while index < size and (source[index].isdigit() or source[index] == "."):
                index += 1

            raw = source[start:index]
            if raw.count(".") > 1:
                raise ExprError("Invalid number.")

            tokens.append(("num", raw))
            continue

        if char.isalpha() or char == "_":
            start = index
            index += 1
            while index < size and (source[index].isalnum() or source[index] == "_"):
                index += 1

            word = source[start:index]
            if word.startswith("_"):
                raise ExprError("Attribute escapes are not allowed.")

            if word in {"and", "or", "not", "true", "false", "null"}:
                tokens.append((word, word))
            else:
                tokens.append(("ident", word))

            continue

        if char == ".":
            tokens.append(("dot", "."))
            index += 1
            continue

        pair = source[index : index + 2]
        if pair in {"==", "!=", "<=", ">="}:
            tokens.append(("op", pair))
            index += 2
            continue

        if char in "<>":
            tokens.append(("op", char))
            index += 1
            continue

        if char in "+-":
            tokens.append(("op", char))
            index += 1
            continue

        if char in "()[]":
            tokens.append((char, char))
            index += 1
            continue

        raise ExprError("Unexpected character.")

    tokens.append(("end", ""))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple]) -> None:
        self.tokens = tokens
        self.index = 0

    def peek(self) -> tuple:
        return self.tokens[self.index]

    def pop(self) -> tuple:
        token = self.tokens[self.index]
        self.index += 1
        return token

    def parse_or(self):
        node = self.parse_and()

        while self.peek() == ("or", "or"):
            self.pop()
            node = ("or", node, self.parse_and())

        return node

    def parse_and(self):
        node = self.parse_not()

        while self.peek() == ("and", "and"):
            self.pop()
            node = ("and", node, self.parse_not())

        return node

    def parse_not(self):
        if self.peek() == ("not", "not"):
            self.pop()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        operator = self.peek()
        if operator[0] == "op" and operator[1] in {"==", "!=", "<", "<=", ">", ">="}:
            self.pop()
            return ("cmp", operator[1], left, self.parse_add())

        return left

    def parse_add(self):
        node = self.parse_unary()

        while self.peek()[0] == "op" and self.peek()[1] in {"+", "-"}:
            operator = self.pop()[1]
            node = ("add", operator, node, self.parse_unary())

        return node

    def parse_unary(self):
        if self.peek() == ("op", "-"):
            self.pop()
            return ("neg", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        """Read a value: brackets, a number, text, a constant or a path.

        Paths start at ``state`` or ``node`` and there are no calls, so a condition can
        read a run's data and nothing else.
        """

        token = self.peek()
        if token[0] == "(":
            self.pop()
            node = self.parse_or()

            if self.peek()[0] != ")":
                raise ExprError("Expected closing parenthesis.")

            self.pop()
            return node

        if token[0] == "num":
            self.pop()
            return ("num", token[1])

        if token[0] == "str":
            self.pop()
            return ("str", token[1])

        if token[0] in {"true", "false", "null"}:
            self.pop()
            return (token[0],)

        if token[0] != "ident":
            raise ExprError("Expected a value.")
        if self.tokens[self.index + 1][0] == "(":
            raise ExprError("Calls are not allowed.")
        if token[1] not in {"state", "node"}:
            raise ExprError("Paths must start at state or node.")

        self.pop()
        parts = [token[1]]

        if token[1] == "node" and self.peek()[0] == "[":
            parts.append(self.parse_step_id())

        while self.peek()[0] == "dot":
            self.pop()
            name = self.pop()
            if name[0] != "ident":
                raise ExprError("Expected a name.")

            parts.append(name[1])

        if len(parts) < 2:
            raise ExprError("Expected a path.")

        return ("path", tuple(parts))

    def parse_step_id(self) -> str:
        """``node["any-id"]``, for step ids that can't be written as a name."""

        self.pop()
        name = self.pop()
        if name[0] != "str" or self.pop()[0] != "]":
            raise ExprError("Expected a step in quotes.")
        if self.peek()[0] == "(":
            raise ExprError("Calls are not allowed.")

        return name[1]


def _eval(node, state: dict):
    """Work out a parsed condition. Python's own ``eval`` is never used."""

    kind = node[0]
    if kind == "num":
        raw = node[1]
        return float(raw) if "." in raw else int(raw)

    if kind == "str":
        return node[1]
    if kind == "true":
        return True
    if kind == "false":
        return False
    if kind == "null":
        return None
    if kind == "path":
        return _path(node[1], state)
    if kind == "not":
        return not _eval(node[1], state)
    if kind == "and":
        return bool(_eval(node[1], state)) and bool(_eval(node[2], state))
    if kind == "or":
        return bool(_eval(node[1], state)) or bool(_eval(node[2], state))
    if kind == "neg":
        return -_number(_eval(node[1], state))

    if kind == "add":
        left = _number(_eval(node[1], state))
        right = _number(_eval(node[2], state))
        return left + right if node[1] == "+" else left - right

    if kind == "cmp":
        return _compare(node[1], _eval(node[2], state), _eval(node[3], state))

    raise ExprError("Unknown expression.")


def _path(parts: tuple, state: dict):
    """Follow a path through the run's data.

    A missing part gives ``None``, not an error.
    """

    if parts[0] == "node":
        current = (state or {}).get("node") or {}
    else:
        current = state or {}

    for part in parts[1:]:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]

    return current


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value


def _compare(operator: str, left, right) -> bool:
    """Compare two values.

    Missing values and mixed types are ``False`` for size checks instead of an
    error, so a run does not fail because a fact is not known yet.
    """

    try:
        if operator == "==":
            return left == right
        if operator == "!=":
            return left != right
        if left is None or right is None:
            return False
        if operator == "<":
            return left < right
        if operator == "<=":
            return left <= right
        if operator == ">":
            return left > right

        return left >= right
    except TypeError:
        return False
