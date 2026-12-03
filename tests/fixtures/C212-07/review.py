# aapconv-test: kind=plugin path=action_plugins/myaction.py
class ActionModule:
    def run(self):
        return self._remote_checksum("/x", all_vars={})
