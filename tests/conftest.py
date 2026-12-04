import pytest

from tests.jira_api import JiraApi
from tests.toggl_api import TogglApi


@pytest.fixture
def jira_api() -> JiraApi:
    return JiraApi()


@pytest.fixture
def toggl_api() -> TogglApi:
    return TogglApi()
