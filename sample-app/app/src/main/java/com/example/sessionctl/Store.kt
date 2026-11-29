package com.example.sessionctl

import android.content.Context

const val TAG = "SAMPLE"

/** The saved state, in shared_prefs/sample.xml. */
class Store(context: Context) {
    private val prefs = context.getSharedPreferences("sample", Context.MODE_PRIVATE)

    init {
        // Stands for a value a plugin must not print, such as a private key.
        if (!prefs.contains("fake_token")) prefs.edit().putString("fake_token", "not-a-real-token").apply()
    }

    var greetCount: Int
        get() = prefs.getInt("greet_count", 0)
        set(value) = prefs.edit().putInt("greet_count", value).apply()

    var notifications: Boolean
        get() = prefs.getBoolean("notifications", false)
        set(value) = prefs.edit().putBoolean("notifications", value).apply()

    fun erase() = prefs.edit().clear().apply()
}
