"""Setuptools extension configuration for native accelerators."""

import sys

from setuptools import Extension, setup

try:
    from Cython.Build import cythonize
except ImportError:
    cythonize = None

extra_compile_args = ["/O2"] if sys.platform == "win32" else ["-O3"]

extensions = [
    Extension(
        "hindsight_api.engine.dream._pairwise_c",
        ["hindsight_api/engine/dream/_pairwise_c.pyx"],
        extra_compile_args=extra_compile_args,
    )
]

ext_modules = (
    cythonize(
        extensions,
        compiler_directives={
            "boundscheck": False,
            "cdivision": True,
            "initializedcheck": False,
            "language_level": 3,
            "wraparound": False,
        },
    )
    if cythonize is not None
    else []
)

setup(ext_modules=ext_modules)
