"""Run only the actual timer extension method, without importing arbitrary project code."""
import ast
import sys
import unittest
from types import SimpleNamespace

tree = ast.parse(sys.stdin.read())
pet = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == 'Potato')
method = next(f for f in pet.body if getattr(f,'name','') == 'extend')
allowed = (ast.FunctionDef, ast.arguments, ast.arg, ast.Pass, ast.If, ast.Compare, ast.Return,
           ast.Constant, ast.Assign, ast.AugAssign, ast.Attribute, ast.Name, ast.Load, ast.Store,
           ast.Add, ast.BinOp, ast.Mult, ast.In, ast.NotIn, ast.Is, ast.IsNot, ast.Eq, ast.NotEq,
           ast.Tuple, ast.List, ast.BoolOp, ast.And, ast.Or, ast.Call, ast.Expr)
for n in ast.walk(method):
    if not isinstance(n, allowed) or (isinstance(n, ast.Attribute) and n.attr not in
        ('deadline','remaining','state','update')) or (isinstance(n,ast.Name) and n.id != 'self'):
        sys.exit('测试范围限于纯计时方法：不支持 ' + ast.dump(n)[:100])
    if isinstance(n,ast.Call) and ast.unparse(n) != 'self.update()':
        sys.exit('只允许调用 self.update()')
scope = {'__builtins__': {}}
exec(compile(ast.Module(body=[method], type_ignores=[]), 'tomato_potato.py','exec'), scope)


class ExtendTests(unittest.TestCase):
    def check(self, state, remaining, deadline, expected):
        clock = SimpleNamespace(state=state, remaining=remaining, deadline=deadline, update=lambda: None)
        scope['extend'](clock)
        self.assertEqual((clock.remaining, clock.deadline), expected)

    def test_running(self):
        self.check('运行', 23.5, 123.5, (323.5,423.5))

    def test_paused(self):
        self.check('暂停', 23.5, None, (323.5,None))

    def test_idle(self):
        self.check('待机', 1500, None, (1500,None))

    def test_menu(self):
        menu = next(f for f in pet.body if getattr(f,'name','') == 'contextMenuEvent')
        self.assertTrue(any(isinstance(n,ast.Attribute) and n.attr == 'extend' for n in ast.walk(menu)))


unittest.main(verbosity=2)
