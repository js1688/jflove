import sys, time, importlib.util
spec = importlib.util.spec_from_file_location("xinputmod", "/home/tanjun/文档/code/jflove/scripts/verify/xinput.py")
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
x = mod.X(sys.argv[1])
path = sys.argv[2]
x.clear()
def press_char(ch):
    if ch.isupper(): x.press(ch.lower(), shift=True)
    elif ch == '/': x.press('slash')
    elif ch == '.': x.press('period')
    elif ch == '-': x.press('minus')
    elif ch == '_': x.press('minus', shift=True)
    elif ch == ':': x.press('semicolon', shift=True)
    elif ch == '@': x.press('2', shift=True)
    elif ch == ' ': x.press('space')
    elif ch in mod.SHIFT_SYMBOLS:
        x.press(mod.SHIFT_SYMBOLS[ch])
    else: x.press(ch)
for ch in path: press_char(ch)
time.sleep(0.3)
x.press('Return')
