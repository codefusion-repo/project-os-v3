"""Interpret a visual policy as data. No execution of model-supplied Python."""
import ast
import math
import operator

import numpy as np

from qa_preflight import difference


class InvalidPolicy(ValueError):
    pass


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Lt: operator.lt, ast.Gt: operator.gt,
       ast.LtE: operator.le, ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
ACTIONS = {"wait": 0, "stop": 0, "tap": 2, "swipe": 5}
SENSORS = {"frac": 10, "cx": 10, "cy": 10, "change": 4, "effect": 4, "diff": 5}


def scalar(value):
    if type(value) not in (int, float, bool) or not -1e12 <= value <= 1e12:
        raise InvalidPolicy("invalid scalar")
    return value


class Scene:
    def __init__(self, image, previous, references, effect):
        self.effect = image if effect is None else effect
        self.image = image
        self.previous = previous
        self.references = references

    def measure(self, name, args):
        if name == "diff":
            index, *args = args
            if type(index) is not int or not 0 <= index < len(self.references):
                raise InvalidPolicy("unknown reference")
            baseline = self.references[index]
        else:
            baseline = self.effect if name == "effect" else self.previous
        height, width = self.image.shape[:2]
        left, top, right, bottom, *color = args
        if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
            raise InvalidPolicy("invalid region")
        x, y = int(left * width / 1000), int(top * height / 1000)
        area = np.s_[y:math.ceil(bottom * height / 1000), x:math.ceil(right * width / 1000)]
        patch = self.image[area]
        if not color:
            return difference(baseline[area], patch)
        hit = np.all((patch >= color[:3]) & (patch <= color[3:]), axis=2)
        if name == "frac":
            return float(hit.mean())
        if not hit.any():
            return -1
        rows, cols = np.nonzero(hit)
        origin, positions, size = (x, cols, width) if name == "cx" else (y, rows, height)
        return round(1000 * (origin + float(positions.mean()) + .5) / size)


def expression(node, values, scene):
    def read(child):
        return scalar(expression(child, values, scene))

    if isinstance(node, ast.Constant):
        return scalar(node.value)
    if isinstance(node, ast.Name) and node.id in values:
        return values[node.id]
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return not read(node.operand)
        if isinstance(node.op, ast.USub):
            return -read(node.operand)
    if isinstance(node, ast.BoolOp):
        check = all if isinstance(node.op, ast.And) else any
        return check(read(child) for child in node.values)
    if isinstance(node, ast.Compare):
        left = read(node.left)
        for op, other in zip(node.ops, node.comparators):
            right = read(other)
            if type(op) not in OPS or not OPS[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](read(node.left), read(node.right))
    if isinstance(node, ast.IfExp):
        return read(node.body if read(node.test) else node.orelse)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name = node.func.id
        args = [read(arg) for arg in node.args]
        if name in SENSORS and len(args) == SENSORS[name]:
            return scene.measure(name, args)
        if name in ("max", "min") and args:
            return (max if name == "max" else min)(args)
        if name in ("abs", "round") and len(args) == 1:
            return (abs if name == "abs" else round)(*args)
    raise InvalidPolicy("unsupported expression")


def action(node, read):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.keywords:
        raise InvalidPolicy("expected action")
    name = node.func.id
    if ACTIONS.get(name) != len(node.args):
        raise InvalidPolicy("invalid action")
    args = tuple(round(read(x)) for x in node.args)
    if any(not 0 <= v <= 1000 for v in args[:4]) or (name == "swipe" and not 50 <= args[4] <= 1000):
        raise InvalidPolicy("gesture out of bounds")
    return name, args


class Pilot:
    def __init__(self, source, references, *, variant=0, target=1):
        if not isinstance(source, str) or len(source) > 11000:
            raise InvalidPolicy("invalid policy size")
        try:
            tree = ast.parse(source)
        except (SyntaxError, RecursionError) as exc:
            raise InvalidPolicy("invalid policy syntax") from exc
        nodes = list(ast.walk(tree))
        if len(nodes) > 2500 or any(isinstance(n, ast.stmt) and not isinstance(
                n, (ast.Assign, ast.If, ast.Return)) for n in nodes):
            raise InvalidPolicy("unsupported statement or size")
        self.variant = variant
        self.target = target
        self.body = tree.body
        self.references = references

    def decide(self, image, previous=None, *, t=0, n=0, age=999, x=-1, y=-1, trace=None, effect=None):
        if any(item.shape != image.shape for item in self.references):
            raise InvalidPolicy("frame size changed")
        scene = Scene(image, image if previous is None else previous, self.references, effect)
        values = dict(t=t, n=n, age=age, x=x, y=y, variant=self.variant, target=self.target)

        def read(node):
            return scalar(expression(node, values, scene))

        pending = list(reversed(self.body))
        try:
            while pending:
                stmt = pending.pop()
                if isinstance(stmt, ast.If):
                    pending.extend(reversed(stmt.body if read(stmt.test) else stmt.orelse))
                elif isinstance(stmt, ast.Return):
                    if trace is not None:
                        trace.update(values, line=stmt.lineno)
                    return action(stmt.value, read)
                elif len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    values[stmt.targets[0].id] = read(stmt.value)
                else:
                    raise InvalidPolicy("invalid assignment")
        except (ArithmeticError, RecursionError) as exc:
            raise InvalidPolicy("invalid arithmetic") from exc
        raise InvalidPolicy("policy did not return")
