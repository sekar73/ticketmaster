# Postman testing

1. In Postman, choose **Import** and select `ticketmaster.postman_collection.json` and `ticketmaster.postman_environment.json` from this directory.
2. Select the **Ticketmaster Lab — Local (change base_url for GCP)** environment.
3. Confirm `base_url` is `http://localhost:8000` (no trailing slash).
4. Open the collection's **Run** action and run all folders in order with one iteration.

Registration generates a fresh email and random password and stores them in your selected environment. Registration and login automatically save `access_token`; protected requests inherit the collection's Bearer JWT.

For GCP, use the documented SSH tunnel and change `base_url` to `http://localhost:8080`. Do not export or share an environment after running it without clearing passwords and tokens.
