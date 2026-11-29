package com.example.sessionctl

import android.os.Bundle
import android.util.Log
import android.view.View
import android.widget.Button
import android.widget.CheckBox
import android.widget.TextView
import androidx.fragment.app.Fragment

class SettingsFragment : Fragment(R.layout.fragment_settings) {
    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        val store = Store(requireContext())
        val count = view.findViewById<TextView>(R.id.greet_count_text)
        val notify = view.findViewById<CheckBox>(R.id.notify_checkbox)

        fun show() {
            count.text = "Greetings: ${store.greetCount}"
            notify.isChecked = store.notifications
        }
        show()

        notify.setOnCheckedChangeListener { _, checked -> store.notifications = checked }

        view.findViewById<Button>(R.id.erase_button).setOnClickListener {
            store.erase()
            show()
            Log.d(TAG, "erased")
        }
    }
}
