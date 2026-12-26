using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace Luchtar
{
    public static class PlayerBuild
    {
        public static void Run()
        {
            string profile = Environment.GetEnvironmentVariable("LUCHTAR_PROFILE");
            if (profile != "qa" && profile != "release" && profile != "development")
                throw new BuildFailedException("Explicit build profile required");
            bool qa = profile == "qa";
            var target = EditorUserBuildSettings.activeBuildTarget;
            var group = NamedBuildTarget.FromBuildTargetGroup(BuildPipeline.GetBuildTargetGroup(target));
            string[] scenes = EditorBuildSettings.scenes.Where(s => s.enabled).Select(s => s.path).ToArray();
            if (scenes.Length == 0 || scenes.Any(path => !File.Exists(path)))
                throw new BuildFailedException("No valid enabled scenes");
            if (Directory.Exists("Assets/LuchtarQA") != qa)
                throw new BuildFailedException("Wrong QA overlay");
            string id = PlayerSettings.GetApplicationIdentifier(group);
            if (qa)
            {
                if (id.EndsWith(".qa", StringComparison.Ordinal)) throw new BuildFailedException("Use clean inputs");
                PlayerSettings.SetApplicationIdentifier(group, id + ".qa");
                PlayerSettings.productName += " QA";
            }
            if (target == BuildTarget.Android)
            {
                if (!qa) throw new BuildFailedException("Use the approved release pipeline for Android");
                EditorUserBuildSettings.buildAppBundle = false;
                PlayerSettings.Android.useCustomKeystore = false;
            }
            var options = new BuildPlayerOptions {
                scenes = scenes,
                target = target,
                locationPathName = Environment.GetEnvironmentVariable("LUCHTAR_OUTPUT"),
                options = profile == "release" ? BuildOptions.None : BuildOptions.Development,
                extraScriptingDefines = qa ? new[] { "LUCHTAR_QA" } : Array.Empty<string>()
            };
            BuildReport report = BuildPipeline.BuildPlayer(options);
            if (report.summary.result != BuildResult.Succeeded) throw new BuildFailedException("Player failed");
            Debug.Log("LUCHTAR_BUILD_OK " + profile + " " + target);
        }
    }
}
