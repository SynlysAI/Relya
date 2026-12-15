class Simulator:
    """站点演示设备：出库裁决开关与设备连通性由模拟器维护。"""

    @staticmethod
    def allows_outbound(station):
        """返回模拟执行平台的出库裁决。"""
        return station.authorize
