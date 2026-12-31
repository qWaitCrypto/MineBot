# Third-party components

The [MIT license](LICENSE) covers MineBot's own code. The Python package lists
its dependencies in [pyproject.toml](pyproject.toml). Installing it does not
install a Minecraft client or server.

## Game and build tools

- Minecraft Java Edition runs separately. The repository contains registry
  identifiers and gameplay metadata in [contract data](minebot/contract/data).
  The images under [assets/readme](assets/readme) illustrate the project.
- The [Gradle wrapper](minecraft/gradle/wrapper) launches the version pinned
  in its properties file. The launcher scripts carry Apache-2.0 notices.
- [Fabric Loader and Fabric API](https://fabricmc.net/) are resolved by Gradle.
  Each Minecraft module declares its own dependencies.
- The [Baritone builder](tools/build_baritone.py) checks out
  [Baritone v1.18.0](https://github.com/cabaletta/baritone/tree/016cc210434894f371baf0c327ac94907d12dcd3)
  (LGPL-3.0), verifies the revision and applies the
  [local patch](minecraft/client/body/baritone-patches).
  The generated JAR and provenance record stay under the local build directory.

## Optional camera

The [camera dependency inventory](minebot/camera/dependencies.lock.json)
records component versions, source links, license identifiers and selection
status. The [camera build](minecraft/camera/client/build.gradle) resolves
Freecam and Sodium separately. FFmpeg is an external executable. Check the
upstream terms for each component before distributing a binary bundle.
