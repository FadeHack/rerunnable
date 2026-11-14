import socket
import urllib.request

from setuptools import setup

try:
    urllib.request.urlopen("http://example.com/data.csv", timeout=5)
except OSError:
    pass

try:
    socket.create_connection(("example.com", 80), timeout=5).close()
except OSError:
    pass

setup(packages=["install_network"], package_dir={"": "src"})
