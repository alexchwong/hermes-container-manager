#!/bin/bash
# Dedicated disposable runner. Upgrade the same registered distribution in place.
set -euo pipefail
[[ $# == 1 && $1 == --disposable && $EUID == 0 && $WSL_DISTRO_NAME == Ubuntu-24.04 ]]
[[ $(uname -r | tr '[:upper:]' '[:lower:]') == *wsl2* ]]
source /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 ]]
test -f /home/hcm-launch/.local/state/hcm-package/wsl-pair.json
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
apt-get update -qq
apt-get install -y -qq ubuntu-release-upgrader-core
apt-get -y -qq -o Dpkg::Options::=--force-confold full-upgrade
do-release-upgrade -f DistUpgradeViewNonInteractive
