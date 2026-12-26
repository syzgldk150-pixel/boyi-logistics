"""仓库电脑的本地视觉组件。导入时不连接设备、不读配置、不写入运行目录。"""

from .events import query_events

__all__ = ["query_events"]
