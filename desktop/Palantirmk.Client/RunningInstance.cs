using System.Diagnostics;
using System.Runtime.InteropServices;

namespace Palantirmk.Client;

/// <summary>Lets a second start of the program show the window that already runs.</summary>
internal static class RunningInstance
{
    /// <summary>Also checked by the installer, see CloseRunningClient in Palantirmk.Client.iss.</summary>
    public const string MutexName = "Palantirmk.Client.SingleInstance";

    /// <summary>
    /// The installer finds the window by this title to close it, so the title in
    /// Palantirmk.Client.iss must be the same.
    /// </summary>
    public const string WindowTitle = "Palantirmk — Видеонаблюдение";

    public static readonly uint ShowMessage = RegisterWindowMessage("Palantirmk.Client.Show");

    /// <summary>Asks the running program to show its window.</summary>
    /// <returns>False when the window did not appear within the time limit.</returns>
    public static bool Show(TimeSpan timeout)
    {
        // The other copy may still be starting and have no window yet.
        var clock = Stopwatch.StartNew();
        do
        {
            var window = FindWindow(null, WindowTitle);
            if (window != IntPtr.Zero)
            {
                // Windows lets only the program the user has just started come to
                // the front; hand that right over to the running copy.
                GetWindowThreadProcessId(window, out var processId);
                AllowSetForegroundWindow(processId);
                return PostMessage(window, ShowMessage, IntPtr.Zero, IntPtr.Zero);
            }

            Thread.Sleep(100);
        }
        while (clock.Elapsed < timeout);

        return false;
    }

    /// <summary>Brings a minimized window back to the size it had, maximized included.</summary>
    public static void Unminimize(IntPtr window) => ShowWindow(window, ShowWindowRestore);

    private const int ShowWindowRestore = 9;

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern uint RegisterWindowMessage(string name);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr FindWindow(string? className, string title);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(uint processId);

    [DllImport("user32.dll")]
    private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr window, int command);
}
