"""HTTP routes, one module per area.

Nothing is imported here: `sensei.front` loads `routers.hooks` alone, and this
file would otherwise bring every other router, FastAPI and httpx with it.
"""
