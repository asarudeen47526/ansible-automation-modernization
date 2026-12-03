# aapconv-test: kind=plugin path=action_plugins/myaction.py
from ansible.template import Templar


def make(loader):
    return Templar(loader=loader)
