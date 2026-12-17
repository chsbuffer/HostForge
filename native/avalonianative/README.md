# AvaloniaNative

Build an arm64 static archive from the pinned Avalonia source with
Conan 2, uv, .NET 10 and Xcode 26.0.1:

```sh
DEVELOPER_DIR=/Applications/Xcode_26.0.1.app/Contents/Developer task build-avalonianative
task pack-avalonianative RID=osx-arm64
```

`AVALONIA_VERSION` defaults to `AvaloniaNativeVersion` in `Directory.Build.props`, the only version with a
source entry in [`conandata.yml`](conandata.yml); an Avalonia update replaces the entry, and the package locks on
the history of `main` keep the sources of earlier versions.
The macOS 12.0 archive goes to `artifacts/avalonianative/<version>/osx-arm64/`.
Run `task test-avalonianative` after packing to check integration and render text.
