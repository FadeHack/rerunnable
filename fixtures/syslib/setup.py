from setuptools import Extension, setup

setup(
    packages=["syslib"],
    package_dir={"": "src"},
    ext_modules=[Extension("syslib._fast", ["src/syslib/_fast.c"], libraries=["yaml"])],
)
