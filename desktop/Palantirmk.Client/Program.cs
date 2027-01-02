namespace Palantirmk.Client;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        // One window per user session: launching the shortcut again just focuses
        // the existing program instead of opening a second copy.
        using var mutex = new Mutex(true, "Palantirmk.Client.SingleInstance", out var createdNew);
        if (!createdNew)
        {
            return;
        }

        ApplicationConfiguration.Initialize();
        Application.Run(new MainForm());
    }
}
