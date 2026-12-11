from setuptools import setup

setup(
    name="pulse-ui-automation",
    version="1.0.0",
    packages=["app"],
    install_requires=["fastapi", "uvicorn", "playwright"],
)
