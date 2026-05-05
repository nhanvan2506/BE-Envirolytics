from uuid6 import uuid7
from django.db import models
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager

# Create your models here.
class CustomUserManager(BaseUserManager):
    def create_user(self, username, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Email là bắt buộc')
        email = self.normalize_email(email)
        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password) # Hash password tự động
        user.save(using=self._db)
        return user

    # def create_superuser(self, username, email, password=None, **extra_fields):
    #     extra_fields.setdefault('is_staff', True)
    #     return self.create_user(username, email, password, **extra_fields)

class User(AbstractBaseUser):
    
    class Role(models.TextChoices):
            CIVILIAN = 'Civilian', 'Civilian' 
            LOCAL_GOV = 'LocalGovernment', 'Local Government'
            ADMIN = 'Admin', 'Admin'
            
    class Status(models.TextChoices):
        ACTIVE = 'Active', 'Active'
        INACTIVE = 'Inactive', 'Inactive'
        SUSPENDED = 'Suspended', 'Suspended'
    
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    
    username = models.CharField(max_length=64, unique=True)
    email = models.EmailField(unique=True)
    # password_hash = models.CharField(max_length=64)
    first_name = models.CharField(max_length=30)
    last_name = models.CharField(max_length=50)
    phone = models.CharField(max_length=12)
    
    
    region_id = models.IntegerField(default=1)
    role = models.CharField(
            max_length=50,
            choices=Role.choices,
            default=Role.CIVILIAN,
        )
    status = models.CharField(
            max_length=50,
            choices=Status.choices,
            default=Status.ACTIVE,
        )
    email_verified_at = models.DateTimeField(null=True)
    last_login = models.DateTimeField(null=True)
    failed_login_count = models.IntegerField(default=0)
    locked_until = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    objects = CustomUserManager()
    USERNAME_FIELD = 'username'
    REQUIRED_FIELDS = ['email',
                        'first_name',
                        'last_name',
                        'phone',
                        'region_id',
                        'role']
    
    def __str__(self):
        return self.username
    
    def is_active(self):
        return self.status == User.Status.ACTIVE
    
    def is_inactive(self):
        return self.status == User.Status.INACTIVE
    
    def is_suspended(self):
        return self.status == User.Status.SUSPENDED
        
    def get_status(self):
        return self.status
    
    def set_status(self, status):
        self.status = status
        self.save()
        
    def update(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)
        self.save()
    