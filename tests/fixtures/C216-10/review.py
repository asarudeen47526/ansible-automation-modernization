# aapconv-test: kind=plugin path=test_plugins/mytests.py
class TestModule:
    def tests(self):
        return {"even": lambda x: x % 2 == 0}
