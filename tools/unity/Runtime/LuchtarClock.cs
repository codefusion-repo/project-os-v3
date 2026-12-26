#if LUCHTAR_QA && DEVELOPMENT_BUILD && !UNITY_EDITOR
using System;
using System.Collections;
using System.IO;
using UnityEngine;
using Object = UnityEngine.Object;

namespace Luchtar.QA
{
    // Only the QA Player reads the private mailbox. No network listener or exported Android component.
    [DefaultExecutionOrder(-30000)]
    public sealed class LuchtarClock : MonoBehaviour
    {
        private const float LeaseSeconds = 30;
        private string directory;
        private string session;
        private string pending;
        private float originalScale;
        private float originalDelta;
        private float appliedScale;
        private float expires;
        private int remaining;
        private long tick;
        private string mode = "normal";

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void Boot()
        {
            if (!Debug.isDebugBuild) return;
#if UNITY_ANDROID
            if (!Application.identifier.EndsWith(".qa", StringComparison.Ordinal)) return;
            using var player = new AndroidJavaClass("com.unity3d.player.UnityPlayer");
            using var activity = player.GetStatic<AndroidJavaObject>("currentActivity");
            using var files = activity.Call<AndroidJavaObject>("getFilesDir");
            string root = Path.Combine(files.Call<string>("getAbsolutePath"), "luchtar");
#else
            if (!Application.productName.EndsWith(" QA", StringComparison.Ordinal)) return;
            string root = Environment.GetEnvironmentVariable("LUCHTAR_QA_DIR");
            if (string.IsNullOrEmpty(root) || !Path.IsPathRooted(root)) return;
#endif
            Directory.CreateDirectory(root);
            Debug.Log("Luchtar QA Player initialized");
            var host = new GameObject("Luchtar.QA");
            Object.DontDestroyOnLoad(host);
            var clock = host.AddComponent<LuchtarClock>();
            clock.directory = root;
        }

        private string FileAt(string name) => Path.Combine(directory, name);

        private void Publish(string name, string value)
        {
            string path = FileAt(name);
            File.WriteAllText(path + ".tmp", value);
            File.Delete(path);
            File.Move(path + ".tmp", path);
        }

        private void Restore()
        {
            if (mode != "normal")
            {
                // Preserve time changes made independently by the game.
                if (Time.timeScale == appliedScale) Time.timeScale = originalScale;
                if (remaining > 0 && Time.captureDeltaTime == 1f / 60) Time.captureDeltaTime = originalDelta;
            }
            remaining = 0;
            mode = "normal";
        }

        private void Disconnect()
        {
            Restore();
            session = null;
            pending = null;
            StopAllCoroutines();
            if (directory == null) return;
            foreach (string file in new[] { "ready", "in", "out", "frame.png" })
                File.Delete(FileAt(file));
        }

        private void OnDisable() => Disconnect();
        private void OnApplicationFocus(bool focused) { if (!focused) Disconnect(); }
        private void OnApplicationPause(bool paused) { if (paused) Disconnect(); }

        private void Update()
        {
            if (!Application.isFocused || directory == null) return;
            try
            {
                if (Time.deltaTime > 0) tick++;
                if (session == null)
                {
                    Disconnect();
                    session = Guid.NewGuid().ToString("N");
                    Publish("ready", session);
                    expires = Time.realtimeSinceStartup + LeaseSeconds;
                }
                if (Time.realtimeSinceStartup >= expires)
                {
                    Disconnect();
                    return;
                }
                if (mode != "normal" && (Time.timeScale != appliedScale ||
                    Time.captureDeltaTime != (remaining > 0 ? 1f / 60 : originalDelta)))
                {
                    Disconnect();
                    return;
                }
                if (remaining > 0)
                {
                    if (Time.deltaTime > 0 && --remaining == 0)
                    {
                        Time.timeScale = appliedScale = 0;
                        Time.captureDeltaTime = originalDelta;
                        Reply();
                    }
                    return;
                }
                if (pending == null && File.Exists(FileAt("in"))) Receive();
            }
            catch (IOException) { Disconnect(); }
        }

        private void Receive()
        {
            string request = File.ReadAllText(FileAt("in"));
            File.Delete(FileAt("in"));
            string[] parts = request.Split(' ');
            if (parts.Length != 4 || parts[0] != session || !Guid.TryParseExact(parts[1], "N", out _) ||
                !int.TryParse(parts[3], out int steps) || steps < 1 || steps > 60) return;
            pending = parts[1];
            expires = Time.realtimeSinceStartup + LeaseSeconds;
            if (parts[2] == "capture")
            {
                StartCoroutine(Capture());
                return;
            }
            if (parts[2] == "resume") Restore();
            else if (parts[2] != "observe")
            {
                if (mode == "normal")
                {
                    if (Time.timeScale <= 0 || Time.captureDeltaTime != 0) { Reply("busy"); return; }
                    originalScale = Time.timeScale;
                    originalDelta = Time.captureDeltaTime;
                }
                switch (parts[2])
                {
                    case "slow":
                        mode = "slow";
                        Time.timeScale = appliedScale = originalScale / 4;
                        break;
                    case "pause":
                        mode = "paused";
                        Time.timeScale = appliedScale = 0;
                        break;
                    case "step":
                        mode = "paused";
                        remaining = steps;
                        Time.captureDeltaTime = 1f / 60;
                        Time.timeScale = appliedScale = 1;
                        return;
                    default: Reply("invalid"); return;
                }
            }
            Reply();
        }

        private void Reply(string result = "ok")
        {
            Publish("out", $"{pending} {result} {mode} {tick}");
            pending = null;
        }

        private IEnumerator Capture()
        {
            yield return new WaitForEndOfFrame();
            if (pending == null || !Application.isFocused) yield break;
            // Read the Player framebuffer only, never the desktop or the Android display.
            var source = new Texture2D(Screen.width, Screen.height, TextureFormat.RGB24, false);
            float factor = 192f / Mathf.Max(Screen.width, Screen.height);
            int width = Mathf.Max(1, Mathf.RoundToInt(Screen.width * factor));
            int height = Mathf.Max(1, Mathf.RoundToInt(Screen.height * factor));
            var small = new Texture2D(width, height, TextureFormat.RGB24, false);
            try
            {
                source.ReadPixels(new Rect(0, 0, Screen.width, Screen.height), 0, 0);
                source.Apply();
                for (int y = 0; y < height; y++)
                    for (int x = 0; x < width; x++)
                        small.SetPixel(x, y, source.GetPixelBilinear((x + .5f) / width, (y + .5f) / height));
                small.Apply();
                File.WriteAllBytes(FileAt("frame.png"), small.EncodeToPNG());
                Reply();
            }
            finally
            {
                Object.Destroy(small);
                Object.Destroy(source);
            }
        }
    }
}
#endif
