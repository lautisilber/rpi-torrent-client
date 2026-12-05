# VPN and service aliases, and the PATH for torrent-manager and remote-copy.
# install.sh installs this as ~/.torrent_toolkit.sh, loaded from ~/.bashrc.
# Edit it in the torrent-tools folder; install.sh overwrites the installed copy.

# transmission service
alias torrent-on='sudo systemctl start transmission-daemon'
alias torrent-off='sudo systemctl stop transmission-daemon'

# vpn
alias vpn-on='sudo wg-quick up wg0'
alias vpn-off='sudo wg-quick down wg0'
alias vpn-whats-my-ip='curl ifconfig.me; echo'

# torrent-manager and remote-copy
case ":$PATH:" in
    *":@INSTALL_DIR@/bin:"*) ;;
    *) export PATH="@INSTALL_DIR@/bin:$PATH" ;;
esac
