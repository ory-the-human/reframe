# reframe on NixOS.
#
# 1. Add this file to `imports` in configuration.nix.
# 2. Create the settings file (it can stay empty; kept out of this file because
#    the Nix store is world-readable):
#      sudo mkdir -p /var/lib/reframe
#      sudo install -m 600 /dev/null /var/lib/reframe/reframe.env
#    The first visit to the web UI sets its password. To manage it outside the UI
#    instead, put WEB_PASSWORD=your-password in that file.
# 3. sudo nixos-rebuild switch, then open http://<this machine>:1992.
#
# Everything else is set in the web UI. To update, change `version` and rebuild.
{ config, pkgs, ... }:
let
  version = "0.2.0";
  backend = config.virtualisation.oci-containers.backend;
in
{
  virtualisation.oci-containers.containers.reframe = {
    image = "ghcr.io/ory-the-human/reframe:${version}";
    # The host's network, so reframe can announce itself over mDNS (Home Assistant
    # discovery). The web UI is on port 1992. DISCOVERY=0 in reframe.env turns it off.
    extraOptions = [ "--network=host" ];
    volumes = [ "/var/lib/reframe:/data" ];
    environmentFiles = [ "/var/lib/reframe/reframe.env" ];
  };

  # `sudo reframe …` runs the CLI in the running container.
  environment.systemPackages = [
    (pkgs.writeShellScriptBin "reframe" ''
      exec ${backend} exec -i $([ -t 0 ] && echo -t) reframe reframe "$@"
    '')
  ];

  systemd.tmpfiles.rules = [ "d /var/lib/reframe 0700 root root -" ];
  networking.firewall.allowedTCPPorts = [ 1992 ];
  networking.firewall.allowedUDPPorts = [ 5353 ];  # mDNS
}
