"""Load the day-trader-skill tools (NSE version) from ../skills."""

import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(folder, name):
    path = os.path.join(ROOT, "skills", folder, name + ".py")
    spec = importlib.util.spec_from_file_location("skill_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


entry = _load("trader-entry", "entry")
exit_ = _load("trader-exit", "exit")
tm = _load("trader-timemachine", "timemachine")
news = _load("trader-news", "news")
scan = _load("trader-scanner", "scan")
