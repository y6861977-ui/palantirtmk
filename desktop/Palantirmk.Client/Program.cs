namespace Palantirmk.Client;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        // One window per user session: launching the shortcut again shows the
        // running window, even from the tray, instead of opening a second copy.
        using var mutex = new Mutex(true, RunningInstance.MutexName, out var createdNew);
        if (!createdNew)
        {
            RunningInstance.Show(TimeSpan.FromSeconds(10));
            return;
        }

        ApplicationConfiguration.Initialize();
        Application.Run(new MainForm());
    }
}
