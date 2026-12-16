import sys


def _apply_instance_args(argv):
    """解析多开参数：--instance N / --instance=N / 单独的数字参数；返回剩余参数。"""
    rest = [argv[0]]
    found = None
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--instance" and index + 1 < len(argv):
            found = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--instance="):
            found = arg.split("=", 1)[1]
            index += 1
            continue
        rest.append(arg)
        index += 1
    if found is None and len(rest) == 2 and str(rest[1]).isdigit():
        found = rest[1]
        rest = rest[:1]
    if found is not None:
        try:
            from app.instance import set_current_instance

            set_current_instance(found)
        except Exception:
            pass
    return rest


def _run() -> None:
    sys.argv = _apply_instance_args(sys.argv)
    # 打包成 exe 后：子进程用同一 exe + --game-window 打开游戏窗
    if "--game-window" in sys.argv:
        from app.game_window import main as game_main

        # 去掉标记，留给 argparse
        sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a != "--game-window"]
        game_main()
        return

    from app.ui import main

    main()


if __name__ == "__main__":
    _run()
