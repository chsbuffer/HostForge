using HostForge.TestInfra;

namespace HostForge.AvaloniaAppHost.Tests;

/// <summary>The Build package's targets on their own, without packed templates.</summary>
public class BuildTargetsTests
{
    [Test]
    public async Task RegistrationsOfTwoFamilies_AreRejected()
    {
        const string skia3 = "ChsBuffer.Avalonia.AppHost";
        const string skia4 = "ChsBuffer.Avalonia.AppHost.Skia4";
        // Registrations as the RID packages write them; earlier packages have no AppHostPackageFamily.
        var cases = new (string Name, (string Rid, string Family)[] Registrations, string? Error)[]
        {
            ("one family", [("win-x64", skia3), ("linux-x64", skia3)], null),
            ("two families", [("win-x64", skia3), ("linux-x64", skia4)], $"Packages of more than one Avalonia AppHost family are referenced: {skia3}, {skia4}."),
            ("two templates", [("win-x64", ""), ("win-x64", skia4)], "More than one Avalonia AppHost template is registered for TargetFramework 'net10.0' and RuntimeIdentifier 'win-x64'"),
        };
        string targets = Path.Combine(RepoContext.RepoRoot, "src", "package-avalonia-apphost", "buildTransitive", "AvaloniaAppHost.targets");
        foreach ((string name, (string Rid, string Family)[] registrations, string? error) in cases)
        {
            string directory = Path.Combine(RepoContext.ArtifactsTestRoot, "avalonia-families", Guid.NewGuid().ToString("N")[..8]);
            Directory.CreateDirectory(directory);
            string items = string.Concat(registrations.Select(registration => $"""
                    <AvaloniaAppHostRids Include="{registration.Rid}">
                      <AppHostPackageFamily>{registration.Family}</AppHostPackageFamily>
                      <AppHostTemplateTfm>net10.0</AppHostTemplateTfm>
                      <AppHostTemplatePath>{registration.Family}/apphost.exe</AppHostTemplatePath>
                      <SingleFileHostTemplatePath>{registration.Family}/singlefilehost.exe</SingleFileHostTemplatePath>
                    </AvaloniaAppHostRids>
                """));
            string project = Path.Combine(directory, "Families.proj");
            await File.WriteAllTextAsync(project, $"""
                <Project>
                  <PropertyGroup>
                    <TargetFramework>net10.0</TargetFramework>
                    <TargetFrameworkIdentifier>.NETCoreApp</TargetFrameworkIdentifier>
                    <TargetFrameworkVersion>v10.0</TargetFrameworkVersion>
                    <RuntimeIdentifier>win-x64</RuntimeIdentifier>
                    <Language>C#</Language>
                  </PropertyGroup>
                  <ItemGroup>
                {items}
                  </ItemGroup>
                  <Import Project="{targets}" />
                </Project>
                """);

            CommandResult result = await CommandRunner.RunAsync(
                "dotnet", $"msbuild \"{project}\" -nologo -t:ResolveAvaloniaAppHostActivation -v:minimal", directory);
            if (error is null)
            {
                AssertEx.Success(result, name);
                continue;
            }
            if (result.ExitCode == 0)
                throw new InvalidOperationException($"{name}: the registrations were accepted.{Environment.NewLine}{result.CombinedOutput}");
            AssertEx.Contains(result.CombinedOutput, error);
        }
    }
}
