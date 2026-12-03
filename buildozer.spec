[app]
title = Genus Meter Sim
package.name = metersim
package.domain = org.metersim
source.dir = .
source.include_exts = py,png,jpg,kv,atlas
version = 0.1
requirements = python3,kivy,pyserial,usb4a,usbserial4a
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,android.permission.USB_PERMISSION
android.features = android.hardware.usb.host
android.api = 33
android.minapi = 21
android.ndk = 25b
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 0
