package com.example.sessionctl

import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.util.Log
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.TextView
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts.OpenDocument
import androidx.activity.result.contract.ActivityResultContracts.PickVisualMedia
import androidx.fragment.app.Fragment

/** Attaches an image, from the system photo picker, and a file, from the system file picker. Nothing is saved. */
class AttachmentsFragment : Fragment(R.layout.fragment_attachments) {
    private val imagePicker = registerForActivityResult(PickVisualMedia()) { uri -> uri?.let(::showImage) }
    private val filePicker = registerForActivityResult(OpenDocument()) { uri -> uri?.let(::showFile) }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        view.findViewById<Button>(R.id.attach_image_button).setOnClickListener {
            imagePicker.launch(PickVisualMediaRequest(PickVisualMedia.ImageOnly))
        }
        view.findViewById<Button>(R.id.attach_file_button).setOnClickListener {
            filePicker.launch(arrayOf("*/*"))
        }
    }

    private fun showImage(uri: Uri) {
        val bytes = read(uri)
        val size = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, size)
        requireView().findViewById<ImageView>(R.id.image_preview).setImageURI(uri)
        val shown = "Image: ${size.outWidth} x ${size.outHeight}, ${bytes.size} bytes"
        requireView().findViewById<TextView>(R.id.image_text).text = shown
        Log.d(TAG, "attached image bytes=${bytes.size}")
    }

    private fun showFile(uri: Uri) {
        val resolver = requireContext().contentResolver
        val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
        val bytes = read(uri)
        requireView().findViewById<TextView>(R.id.file_text).text =
            "File: $name, ${resolver.getType(uri)}, ${bytes.size} bytes"
        Log.d(TAG, "attached file bytes=${bytes.size}")
    }

    /** The whole content: enough to show that the app can read what was picked. */
    private fun read(uri: Uri): ByteArray =
        requireContext().contentResolver.openInputStream(uri)!!.use { it.readBytes() }
}
