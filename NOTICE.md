# Upstream notice

This repository is an independent bridge. It does **not** vendor or redistribute
the source code, MetaHuman assets, npm packages, audio recordings, or model
weights of either upstream project. At runtime the operator must obtain those
projects directly from their authors and comply with their terms.

## Body

- Project: [zangyegui/digital-human](https://github.com/zangyegui/digital-human)
- Reviewed commit: `0dcd2ca89c72192a07ac2e3dbb88e80d16751637` (body API 0.3.0)
- Includes a MetaHuman character and Unreal Engine assets. The upstream README
  says these are subject to the Unreal Engine EULA and MetaHuman terms.
- `Plugins/UnrealMCPToolkit` is a third-party MIT-licensed plugin by Timur
  Ragimkhanov. This bridge does not redistribute the plugin; it only calls the
  documented loopback MCP endpoint.
- The upstream repository has no project-wide LICENSE file (`license: null` on
  GitHub at review time). This bridge therefore does not copy its code.

## Brain

- Project: [shank000/digital-human-brain](https://github.com/shank000/digital-human-brain)
- Reviewed commit: `ac499962079e71de1117a7a331bdcdb4c592aba6`
- The upstream repository has no project-wide LICENSE file (`license: null` on
  GitHub at review time). Some bundled assets have their own conditions,
  including non-commercial share-alike material. This bridge does not copy its
  code or assets.

## This bridge

The MIT license in [LICENSE](LICENSE) applies only to the original code and
documentation in this repository. It does not grant rights to the upstream
projects, their assets, or the models called by them. If you publish a combined
system, review each upstream license and asset terms yourself.
