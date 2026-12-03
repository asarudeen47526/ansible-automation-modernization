# aapconv-test: kind=script path=ci/publish.sh
if ansible-galaxy search mycoll; then echo found; fi
