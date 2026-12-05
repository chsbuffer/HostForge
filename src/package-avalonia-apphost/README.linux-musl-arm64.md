# Avalonia AppHost templates for linux-musl-arm64

Prelinked Avalonia 12 apphost and single-file host templates for .NET 10 and .NET 11 `linux-musl-arm64` (Alpine Linux), with SkiaSharp and HarfBuzzSharp native libraries statically linked.

The executables load `fontconfig` at startup; install it with `apk add fontconfig`.

This package is part of `ChsBuffer.Avalonia.AppHost` (SkiaSharp 3) or `ChsBuffer.Avalonia.AppHost.Skia4` (SkiaSharp 4), as its ID shows. Use that package to include every supported RID; its README describes when the templates apply and the MSBuild properties.
