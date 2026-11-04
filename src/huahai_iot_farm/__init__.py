"""新农户业务只在显式安装时启用；不改变既有设备或管理接口。"""

from .api import create_farm_app, install_farm_routes
from .repository import FarmError, PostgresFarmRepository
from .service import FarmService

__all__ = ["FarmError", "FarmService", "PostgresFarmRepository", "create_farm_app", "install_farm_routes"]
