package com.example.sessionctl

import android.os.Bundle
import androidx.fragment.app.FragmentActivity
import androidx.fragment.app.commit

class MainActivity : FragmentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        if (savedInstanceState == null) {
            supportFragmentManager.commit { add(R.id.container, HomeFragment()) }
        }
    }

    fun openSettings() {
        supportFragmentManager.commit {
            replace(R.id.container, SettingsFragment())
            addToBackStack(null)
        }
    }
}
