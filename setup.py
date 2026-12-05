from setuptools import Extension, setup

setup(
    ext_modules=[Extension('lucid._rawscan', ['src/lucid/_rawscan.c'], optional=True,
                           define_macros=[('Py_LIMITED_API', '0x030A0000')], py_limited_api=True)],
    options={'bdist_wheel': {'py_limited_api': 'cp310'}},
)
