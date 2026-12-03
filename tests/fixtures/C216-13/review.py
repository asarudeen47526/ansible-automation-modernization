# aapconv-test: kind=plugin path=action_plugins/myaction.py
from ansible.template import Templar


def make(loader, shared):
    return Templar(loader=loader, shared_loader_obj=shared)
