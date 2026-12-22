return {
    LrSdkVersion = 15.1,
    LrSdkMinimumVersion = 14.0,
    LrToolkitIdentifier = 'com.lightroombgtest.minimal',
    LrPluginName = 'BG Test (Lightroom AI)',

    VERSION = { major = 0, minor = 1, revision = 0, build = 1 },

    LrLibraryMenuItems = {
        {
            title = LOC("$$$/BgTest/Menu=Export AI Background Masks (Test)..."),
            file = 'RunBackgroundTest.lua',
        },
    },
}
