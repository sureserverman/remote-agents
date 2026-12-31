# Publishing the OpenCode package to npm

1. Run `bash scripts/pack-opencode.sh` on the commit to publish. It refuses uncommitted
   sources, builds the package into a new folder and prints that folder.
2. In that folder, run `npm login`, then `npm publish`.

The version comes from `VERSION`; npm takes each version once.
