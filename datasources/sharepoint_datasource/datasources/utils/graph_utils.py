import requests
import logging
import mimetypes
import os
import urllib.parse
from dify_plugin.entities.datasource import OnlineDriveFile, OnlineDriveFileBucket, OnlineDriveBrowseFilesResponse

logger = logging.getLogger(__name__)

# Python 3.12's mimetypes has no built-in entry for the Office Open XML formats. On a runtime
# without a system MIME database these files would be reported as application/octet-stream.
_OFFICE_MIME_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


def parse_path(prefix: str, access_token: str) -> tuple[str, str]:
    """
    Parse path to determine resource_id and item_id

    Args:
        prefix: Path prefix, format as "resource_id" or "resource_id/path/to/folder"
        access_token: Access token

    Returns:
        Tuple (resource_id, item_id), where item_id may be empty
    """

    if not prefix or prefix.strip() == "":
        return "", ""  # Empty prefix means list all resources

    prefix = prefix.strip("/")
    if not prefix:
        return "", ""

    parts = prefix.split("/", 1)
    resource_id = parts[0]

    item_id = parts[1] if len(parts) > 1 else ""

    return resource_id, item_id


def _validate_next_link(next_link: str, base_url: str) -> None:
    """
    Make sure a continuation URL points at the configured Graph API before it is requested.

    next_page_parameters come back from the client, and the request carries the user's
    bearer token, so only an HTTPS URL on the Graph host and API version is followed.
    """
    parsed = urllib.parse.urlsplit(next_link) if isinstance(next_link, str) else None
    base = urllib.parse.urlsplit(base_url)
    if (
        parsed is None
        or parsed.scheme != "https"
        or parsed.netloc.lower() != base.netloc.lower()
        or not parsed.path.startswith(base.path.rstrip("/") + "/")
    ):
        raise ValueError("Invalid pagination continuation link. Please reload the file list.")


def _get_page(url: str, headers: dict, params: dict, next_page_parameters: dict, base_url: str):
    """
    Request the first page, or the page an earlier response's @odata.nextLink points at.

    Graph pages these collections with an opaque $skiptoken, so the nextLink is requested
    exactly as returned. A legacy {"skip": N} continuation is ignored: listing restarts.
    """
    next_link = (next_page_parameters or {}).get("next_link")
    if next_link:
        _validate_next_link(next_link, base_url)
        return requests.get(next_link, headers=headers, timeout=30)
    return requests.get(url, headers=headers, params=params, timeout=30)


def _next_page_parameters(results: dict) -> tuple[bool, dict]:
    """Keep the whole @odata.nextLink so the next request continues where this one stopped."""
    odata_next_link = results.get("@odata.nextLink")
    if not odata_next_link:
        return False, {}
    return True, {"next_link": odata_next_link}


def list_all_resources(
    base_url: str, resource: str, headers: dict, max_keys: int, next_page_parameters: dict, bucket_name: str
) -> OnlineDriveBrowseFilesResponse:
    """
    List all resources (sites/groups)
    """
    # Build query parameters for Graph API
    params = {"$top": max_keys, "$select": "id,displayName,name,webUrl"}
    if resource == "sites":
        params["search"] = "*"

    # Send HTTP request to Graph API
    url = f"{base_url}/{resource}"
    response = _get_page(url, headers, params, next_page_parameters, base_url)

    # Check authentication errors
    if response.status_code == 401:
        raise ValueError(
            "Authentication failed (401 Unauthorized). Access token may have expired. "
            "Please refresh or re-authorize the connection."
        )
    elif response.status_code != 200:
        raise ValueError(f"Failed to list {resource}: {response.status_code} - {response.text[:200]}")

    # Parse response
    results = response.json()

    items = results.get("value", [])

    files = []
    for item in items:
        # Each item is treated as a folder
        name = item.get("displayName") or item.get("name", "")
        files.append(
            OnlineDriveFile(
                id=item.get("id", ""),
                name=name,
                size=0,  # Sites/Groups don't have size
                type="folder",  # Sites/Groups are folders
            )
        )

    # Handle pagination - Graph API returns the next page as @odata.nextLink
    is_truncated, next_page_parameters = _next_page_parameters(results)

    return OnlineDriveBrowseFilesResponse(
        result=[
            OnlineDriveFileBucket(
                bucket=bucket_name, files=files, is_truncated=is_truncated, next_page_parameters=next_page_parameters
            )
        ]
    )


def browse_drive(
    base_url: str,
    resource: str,
    resource_id: str,
    item_id: str,
    headers: dict,
    max_keys: int,
    next_page_parameters: dict,
    bucket_name: str,
) -> OnlineDriveBrowseFilesResponse:
    """
    Browse drive content of a specific resource (site/group)
    """
    # Build URL for the default drive
    if not item_id:
        # List root items in the default drive
        url = f"{base_url}/{resource}/{resource_id}/drive/root/children"
    else:
        # List items in a specific folder path
        url = f"{base_url}/{resource}/{resource_id}/drive/items/{item_id}/children"

    # Build query parameters
    params = {"$top": max_keys, "$select": "id,name,size,folder,file,lastModifiedDateTime"}

    response = _get_page(url, headers, params, next_page_parameters, base_url)

    # Check authentication errors
    if response.status_code == 401:
        raise ValueError(
            "Authentication failed (401 Unauthorized). Access token may have expired. "
            "Please refresh or re-authorize the connection."
        )
    elif response.status_code == 404:
        raise ValueError(f"{resource.capitalize()} '{resource_id}' or path '{item_id}' not found.")
    elif response.status_code != 200:
        raise ValueError(f"Failed to list drive items: {response.status_code} - {response.text[:200]}")

    # Parse response
    results = response.json()
    items = results.get("value", [])

    files = []
    for item in items:
        # Check if it's a folder (has 'folder' facet)
        is_folder = "folder" in item
        file_type = "folder" if is_folder else "file"
        size = 0 if is_folder else int(item.get("size", 0))

        files.append(
            OnlineDriveFile(
                id=f"{resource_id}/{item.get('id', '')}", name=item.get("name", ""), size=size, type=file_type
            )
        )

    # Handle pagination - Graph API returns the next page as @odata.nextLink
    is_truncated, next_page_parameters = _next_page_parameters(results)
    return OnlineDriveBrowseFilesResponse(
        result=[
            OnlineDriveFileBucket(
                bucket=resource_id, files=files, is_truncated=is_truncated, next_page_parameters=next_page_parameters
            )
        ]
    )


def get_mime_type_from_filename(filename: str) -> str:
    """Determine MIME type from file extension."""
    mime_type, _ = mimetypes.guess_type(filename)
    if not mime_type:
        mime_type = _OFFICE_MIME_TYPES.get(os.path.splitext(filename)[1].lower())
    return mime_type or "application/octet-stream"


def download_file(base_url: str, resource: str, file_id: str, headers: dict, get_mime_type_from_filename):
    try:
        # For SharePoint, we need to determine if this is a direct drive item
        # file_id may be in format "resource_id/drive_item_id" or just "drive_item_id"
        resource_id, item_id = file_id.split("/", 1)

        metadata_url = f"{base_url}/{resource}/{resource_id}/drive/items/{item_id}"
        content_url = f"{base_url}/{resource}/{resource_id}/drive/items/{item_id}/content"

        # First, get file metadata
        metadata_params = {"$select": "id,name,size,folder,file"}
        metadata_response = requests.get(metadata_url, headers=headers, params=metadata_params, timeout=30)

        if metadata_response.status_code == 401:
            logger.error(f"Authentication failed: {metadata_response.text[:200]}")
            raise ValueError(
                "Authentication failed (401 Unauthorized). Access token may have expired. "
                "Please refresh or re-authorize the connection."
            )
        elif metadata_response.status_code == 404:
            logger.error(f"File not found: {item_id}")
            raise ValueError(f"File with ID '{item_id}' not found.")
        elif metadata_response.status_code != 200:
            logger.error(f"Failed to get file metadata: {metadata_response.status_code}")
            raise ValueError(f"Failed to get file metadata: {metadata_response.status_code}")

        file_metadata = metadata_response.json()
        file_name = file_metadata.get("name", "unknown")

        # Check if it's a folder (has 'folder' facet in SharePoint)
        if "folder" in file_metadata:
            raise ValueError(f"Cannot download folder '{file_name}'. Please select a file.")

        # Use SharePoint Graph API to download file content
        content_response = requests.get(
            content_url,
            headers=headers,
            timeout=60,  # Use longer timeout for file downloads
            stream=True,  # Stream response for large files
        )

        if content_response.status_code == 401:
            logger.error("Authentication failed during file download")
            raise ValueError(
                "Authentication failed during file download. " "Please refresh or re-authorize the connection."
            )
        elif content_response.status_code == 404:
            logger.error(f"File content not found: {item_id}")
            raise ValueError(f"File content with ID '{item_id}' not found.")
        elif content_response.status_code != 200:
            logger.error(f"Failed to download file: {content_response.status_code}")
            raise ValueError(f"Failed to download file: {content_response.status_code}")

        # Get content
        file_content = content_response.content

        # Determine MIME type from file extension. For an extension that cannot be
        # resolved, fall back to the MIME type Graph reports for the item.
        mime_type = get_mime_type_from_filename(file_name)
        if mime_type == "application/octet-stream":
            mime_type = file_metadata.get("file", {}).get("mimeType") or mime_type

        return file_content, file_name, mime_type

    except requests.exceptions.RequestException as e:
        logger.error(f"Network error: {e}")
        raise ValueError(f"Network error occurred while downloading file: {str(e)}") from e
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        raise
