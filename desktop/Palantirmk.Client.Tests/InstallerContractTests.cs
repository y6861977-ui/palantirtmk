using Xunit;

namespace Palantirmk.Client.Tests;

public class InstallerContractTests
{
    /// <summary>The installer closes a running client by these two names.</summary>
    [Fact]
    public void InstallerKnowsTheMutexAndTheWindowTitle()
    {
        var script = File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "Palantirmk.Client.iss"));

        Assert.Contains($"ClientMutex = '{RunningInstance.MutexName}';", script);
        Assert.Contains($"ClientWindowTitle = '{RunningInstance.WindowTitle}';", script);
    }
}
