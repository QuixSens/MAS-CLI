plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val media3Version = "1.11.1"

val requirementsFile = rootProject.file("python-requirements.txt")   // owned by WP-P

// Staged by scripts/Build-AndroidTV.ps1.
val staging = layout.buildDirectory.dir("wt-staging")
val stagingPython = staging.map { it.dir("python").asFile }
val stagingAssets = staging.map { it.dir("assets").asFile }
stagingPython.get().mkdirs()
stagingAssets.get().mkdirs()

// Release signing: keystore details come from the environment (set by Build-AndroidTV.ps1 for -Release and -Phone).
val ksFile = System.getenv("WT_KEYSTORE")

android {
    namespace = "com.watchtracker.tv"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.watchtracker.tv"
        minSdk = 24
        targetSdk = 36
        // Minutes since 1970, set by Build-AndroidTV.ps1: every build is newer than the one before, so it installs over it.
        versionCode = System.getenv("WT_VERSION_CODE")?.toInt() ?: 2
        versionName = System.getenv("WT_VERSION_NAME") ?: "0.2.0"
        // armeabi-v7a = the TV, arm64-v8a = phones (Build-AndroidTV.ps1 -Phone)
        ndk { abiFilters += (System.getenv("WT_ABIS") ?: "armeabi-v7a").split(",") }
    }

    signingConfigs {
        if (ksFile != null) {
            create("wt") {
                storeFile = file(ksFile)
                storePassword = System.getenv("WT_KEYSTORE_PASS")
                keyAlias = System.getenv("WT_KEY_ALIAS") ?: "watchtracker"
                keyPassword = System.getenv("WT_KEYSTORE_PASS")
            }
        }
    }

    buildTypes {
        debug {
            isDebuggable = true
            if (ksFile != null) signingConfig = signingConfigs.getByName("wt")
        }
        release {
            isMinifyEnabled = false
            if (ksFile != null) signingConfig = signingConfigs.getByName("wt")
        }
    }

    sourceSets {
        getByName("main") { assets.srcDir(stagingAssets) }
    }

    packaging {
        jniLibs { useLegacyPackaging = true }   // extract libmoviebox_bridge.so to nativeLibraryDir
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
        freeCompilerArgs += "-opt-in=androidx.media3.common.util.UnstableApi"
    }

    buildFeatures { buildConfig = true }
    testOptions { unitTests.isReturnDefaultValues = true }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        buildPython(System.getenv("WT_BUILD_PYTHON") ?: "python3.11")
        pip { install("-r", requirementsFile.absolutePath) }
        extractPackages("certifi")
    }
    sourceSets {
        getByName("main") { srcDir(stagingPython) }
        // Diagnostic module used only by debug builds when watchweb.android_host is not present yet.
        getByName("debug") { srcDir("src/debugStub/python") }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.16.0")
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("androidx.media3:media3-exoplayer:$media3Version")
    implementation("androidx.media3:media3-exoplayer-hls:$media3Version")
    implementation("androidx.media3:media3-exoplayer-dash:$media3Version")
    implementation("androidx.media3:media3-ui:$media3Version")
    implementation("androidx.media3:media3-datasource:$media3Version")
    implementation("androidx.media3:media3-datasource-okhttp:$media3Version")      // Net.kt
    implementation("androidx.work:work-runtime:2.11.2")                   // SyncWorker
    implementation("com.journeyapps:zxing-android-embedded:4.3.0")       // scan the PC's sync code
    // Dolby / DTS audio in software: most phones have no decoder for it (a TV has). Used after the device's own.
    implementation("org.jellyfin.media3:media3-ffmpeg-decoder:1.9.0+1")
    testImplementation("junit:junit:4.13.2")
}
