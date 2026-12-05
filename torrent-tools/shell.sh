# Puts torrent-manager and remote-copy on your PATH.
# install.sh installs this as ~/.torrent_tools.sh, loaded from ~/.bashrc.
# Edit it in the torrent-tools folder; install.sh overwrites the installed copy.

case ":$PATH:" in
    *":@INSTALL_DIR@/bin:"*) ;;
    *) export PATH="@INSTALL_DIR@/bin:$PATH" ;;
esac
