"""Setup configuration for statistical arbitrage trading system."""

from setuptools import find_packages, setup

setup(
    name="statistical-arbitrage-binance",
    version="0.1.0",
    description="Automated statistical arbitrage trading system for Binance cryptocurrency markets",
    author="Ivan Hahanov",
    author_email="",
    packages=find_packages(where="src"),
    package_dir={"": "src"},
    python_requires=">=3.11",
    install_requires=[
        "fastapi>=0.104.0",
        "uvicorn[standard]>=0.24.0",
        "ccxt>=4.1.0",
        "pandas>=2.1.0",
        "numpy>=1.24.0",
        "scipy>=1.11.0",
        "asyncpg>=0.29.0",
        "psycopg2-binary>=2.9.0",
        "alembic>=1.12.0",
        "redis>=5.0.0",
        "backtrader>=1.9.76.123",
        "prometheus-client>=0.18.0",
        "loguru>=0.7.2",
        "python-dotenv>=1.0.0",
        "pydantic>=2.4.0",
        "pydantic-settings>=2.0.0",
        "pyyaml>=6.0.1",
        "httpx>=0.25.0",
        "aiohttp>=3.8.6",
    ],
    extras_require={
        "dev": [
            "pytest>=7.4.0",
            "pytest-asyncio>=0.21.0",
            "pytest-cov>=4.1.0",
            "pytest-mock>=3.11.0",
            "black>=23.9.0",
            "flake8>=6.0.0",
            "mypy>=1.6.0",
            "pre-commit>=3.4.0",
            "types-redis>=4.6.0",
            "types-pyyaml>=6.0.0",
        ]
    },
    classifiers=[
        "Development Status :: 3 - Alpha",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Office/Business :: Financial :: Investment",
        "Topic :: Scientific/Engineering :: Mathematics",
    ],
    keywords="trading cryptocurrency arbitrage binance quantitative-finance",
)
