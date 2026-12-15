"""Manage station configuration and membership with Django Admin."""

from django.contrib import admin

from .models import MaterialBinding, Membership, PlaneIdentity, Slot, Station


@admin.register(Station)
class StationAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "online", "status", "plane_station_id", "plane_location_id")
    readonly_fields = ("online", "sink_online", "authorize", "status", "light_on")
    search_fields = ("slug", "name", "plane_station_id")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("station", "user", "role", "department")
    list_filter = ("station", "role")
    search_fields = ("user__username", "department")
    autocomplete_fields = ("user",)


@admin.register(PlaneIdentity)
class PlaneIdentityAdmin(admin.ModelAdmin):
    """在后台按 Plane 用户资料定位需要分配角色的本地用户。"""

    list_display = ("display_name", "email", "plane_user_id", "deployment_id", "user")
    list_select_related = ("user",)
    search_fields = ("display_name", "user__email", "plane_user_id")
    readonly_fields = ("deployment_id", "plane_user_id", "display_name", "user")

    @admin.display(description="邮箱", ordering="user__email")
    def email(self, identity):
        """显示 Plane 最近一次确认的邮箱。"""
        return identity.user.email

    def has_add_permission(self, request):
        """身份只在 Plane 登录成功后创建。"""
        return False

    def has_delete_permission(self, request, obj=None):
        """保留身份关联，停用账号时通过本地用户状态撤销访问。"""
        return False


@admin.register(Slot)
class SlotAdmin(admin.ModelAdmin):
    list_display = ("station", "code", "kind", "zone", "cabinet")
    list_filter = ("station", "kind", "zone")
    search_fields = ("code", "cabinet", "zone")
    identity_fields = ("station", "code", "kind", "zone", "cabinet")
    fields = (*identity_fields, "device_id", "column", "row", "max_height_mm", "display_column", "display_row")

    def get_readonly_fields(self, request, obj=None):
        return self.identity_fields if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MaterialBinding)
class MaterialBindingAdmin(admin.ModelAdmin):
    """条码到 Plane 批次的绑定；未绑定条码的事件保留待核对。"""

    list_display = ("station", "barcode", "lot_id", "unit", "quantity", "created_at")
    list_filter = ("station",)
    search_fields = ("barcode", "lot_id")
