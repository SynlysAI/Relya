"""Manage station configuration and membership with Django Admin."""

from django.contrib import admin

from .models import Membership, Slot, Station


@admin.register(Station)
class StationAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "online", "status")
    readonly_fields = ("online", "sink_online", "authorize", "status", "light_on")
    search_fields = ("slug", "name")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("station", "user", "role", "department")
    list_filter = ("station", "role")
    search_fields = ("user__username", "department")


@admin.register(Slot)
class SlotAdmin(admin.ModelAdmin):
    list_display = ("station", "code", "kind", "zone", "cabinet")
    list_filter = ("station", "kind", "zone")
    search_fields = ("code", "cabinet", "zone")
    fields = ("station", "code", "kind", "zone", "cabinet")

    def get_readonly_fields(self, request, obj=None):
        return self.fields if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False
