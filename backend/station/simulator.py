from .models import DeliveryReceipt


class Simulator:
    """站点演示设备与模拟事实接收端。"""

    @staticmethod
    def allows_outbound(station):
        """返回模拟执行平台的出库裁决。"""
        return station.authorize

    @staticmethod
    def deliver(event, now):
        """返回已持久确认的时间，模拟接收端离线时留待重试。"""
        receipt = DeliveryReceipt.objects.filter(event=event).first()
        if receipt is None and event.station.sink_online:
            receipt, _ = DeliveryReceipt.objects.get_or_create(
                event=event, defaults={"received_at": now}
            )
        return receipt.received_at if receipt else None
