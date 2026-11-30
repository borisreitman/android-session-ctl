package com.example.sessionctl

import android.os.Bundle
import android.util.Log
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.fragment.app.Fragment
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

class HomeFragment : Fragment(R.layout.fragment_home) {
    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        val store = Store(requireContext())
        val name = view.findViewById<EditText>(R.id.name_input)
        val greeting = view.findViewById<TextView>(R.id.greeting_text)
        val status = view.findViewById<TextView>(R.id.load_status)
        val items = view.findViewById<LinearLayout>(R.id.item_list)
        val load = view.findViewById<Button>(R.id.load_button)

        view.findViewById<Button>(R.id.greet_button).setOnClickListener {
            val who = name.text.toString().ifBlank { "world" }
            greeting.text = "Hello, $who!"
            store.greetCount += 1
            Log.d(TAG, "greeted count=${store.greetCount}")
        }

        // Finishes after a delay, so there is something to wait for. No spinner:
        // an animation would keep `uiautomator dump` from ever seeing an idle screen.
        load.setOnClickListener {
            load.isEnabled = false
            status.text = "Loading..."
            items.removeAllViews()
            viewLifecycleOwner.lifecycleScope.launch {
                delay(3000)
                listOf("Apple", "Banana", "Cherry").forEach { item ->
                    val row = layoutInflater.inflate(R.layout.item_row, items, false) as TextView
                    row.text = item
                    items.addView(row)
                }
                status.text = "Loaded ${items.childCount} items"
                load.isEnabled = true
                Log.d(TAG, "loaded items=${items.childCount}")
            }
        }

        view.findViewById<Button>(R.id.settings_button).setOnClickListener {
            (requireActivity() as MainActivity).openSettings()
        }

        view.findViewById<Button>(R.id.attachments_button).setOnClickListener {
            (requireActivity() as MainActivity).openAttachments()
        }
    }
}
