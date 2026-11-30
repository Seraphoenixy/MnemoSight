"""Setuptools extension configuration for native accelerators."""

import sys

from Cython.Build import cythonize
from setuptools import Extension, setup

extra_compile_args = ["/O2"] if sys.platform == "win32" else ["-O3"]

extensions = [
    Extension(
        "hindsight_api.engine.dream._pairwise_c",
        ["hindsight_api/engine/dream/_pairwise_c.pyx"],
        extra_compile_args=extra_compile_args,
    )
]

setup(
    ext_modules=cythonize(
        extensions,
        compiler_directives={
            "boundscheck": False,
            "cdivision": True,
            "initializedcheck": False,
            "language_level": 3,
            "wraparound": False,
        },
    )
)
