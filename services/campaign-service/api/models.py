from django.db import models
from uuid6 import uuid7


# Create your models here.
class Campaign(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    creator_gov_id = models.UUIDField(default=uuid7, editable=False)
    title = models.CharField(max_length=100)
    description = models.TextField()
    start_at = models.DateField()
    end_at = models.DateField()
    region_id = models.IntegerField()
    status = models.CharField(max_length=20, choices=[('draft', 'Draft'),
                                                        ('published', 'Published'),
                                                        ('in_progress', 'In Progress'),
                                                        ('completed', 'Completed'),
                                                        ('cancelled', 'Cancelled'),
                                                        ('archived', 'Archived')])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

class Activity(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    campaign_id = models.ForeignKey(Campaign, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    description = models.TextField()
    status = models.CharField(max_length=20, choices=[('planned', 'Planned'),
                                                        ('open', 'Open'),
                                                        ('in_progress', 'In Progress'),
                                                        ('completed', 'Completed'),
                                                        ('cancelled', 'Cancelled')])
    start_at = models.DateField()
    end_at = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    

    def __str__(self):
        return self.name

class Participant(models.Model):
    activity_id = models.ForeignKey(Activity, on_delete=models.CASCADE)
    user_id = models.UUIDField(default=uuid7)
    status = models.CharField(max_length=20, choices=[('pending', 'Pending'),
                                                        ('approved', 'Approved'),
                                                        ('rejected', 'Rejected'),
                                                        ('cancelled', 'Cancelled')])
    description = models.TextField()
    joined_at = models.DateTimeField(auto_now_add=True)
    left_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name
