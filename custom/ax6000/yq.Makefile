# AX6000 wrapper for the official statically linked ARM64 yq release.
# Avoids compiling golang-bootstrap + golang1.26 from source solely for yq.
include $(TOPDIR)/rules.mk

PKG_NAME:=yq
PKG_VERSION:=4.54.1
PKG_RELEASE:=2
PKG_LICENSE:=MIT
PKG_MAINTAINER:=JonathanChan-geek

include $(INCLUDE_DIR)/package.mk

define Download/yq-bin
  URL:=https://github.com/mikefarah/yq/releases/download/v$(PKG_VERSION)
  URL_FILE:=yq_linux_arm64
  FILE:=yq-$(PKG_VERSION)-linux-arm64
  HASH:=189088da0c6429ec5178dfaab1a114805f6cab0b61b165ab236efedf1d57a71b
endef

define Package/yq
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Portable command-line YAML processor (official ARM64 binary)
  URL:=https://mikefarah.gitbook.io/yq/
  DEPENDS:=@TARGET_mediatek_filogic
endef

define Package/yq/description
  The aim of the project is to be the jq or sed of yaml files.
endef

define Build/Prepare
	$(INSTALL_DIR) $(PKG_BUILD_DIR)
	$(CP) $(DL_DIR)/yq-$(PKG_VERSION)-linux-arm64 $(PKG_BUILD_DIR)/yq
	chmod 0755 $(PKG_BUILD_DIR)/yq
endef

define Build/Configure
endef

define Build/Compile
endef

define Package/yq/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/yq $(1)/usr/bin/yq
endef

$(eval $(call Download,yq-bin))
$(eval $(call BuildPackage,yq))
