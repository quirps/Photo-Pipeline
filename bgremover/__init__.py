"""Standalone batch background remover.

Reuses the product-staging engine in ``kit/server/stage.py``: everything outside
the product is replaced with a matched paper field, and a lasso diff score
reports any edit that lands inside the product outline.
"""

__version__ = "0.1.0"
