# aapconv-test: kind=plugin path=library/mymod.py
def check(module, spec):
    module._check_required_arguments(spec)
