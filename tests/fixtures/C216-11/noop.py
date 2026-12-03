# aapconv-test: kind=plugin path=filter_plugins/myfilters.py
class MyFilterError(Exception):
    pass


class FilterModule:
    def filters(self):
        return {}
