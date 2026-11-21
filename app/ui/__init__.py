"""平台前端 v2：设计令牌、外壳、组件与页面。

零依赖、无构建链。页面由 Python 渲染，交互放在 assets/ui/app.js。
旧页面在迁移完成前继续使用 ui_ai.shell；新页面统一走 ui.layout.page。
"""

from . import components, icons, layout, tokens, view_models  # noqa: F401

__all__ = ["components", "icons", "layout", "tokens", "view_models"]
